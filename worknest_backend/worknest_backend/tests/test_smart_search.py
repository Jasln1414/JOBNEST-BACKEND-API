"""Smart search: spelling, word forms, other names, best match first, and jobs that fit a candidate."""
from datetime import date
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from Empjob import search
from Empjob.models import ApplyedJobs, Jobs

from .base import PortalData

SEARCH = '/api/empjob/search/'
FOR_YOU = '/api/empjob/recommended/'


class SmartSearchTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.job.delete()
        self.python = self.add('Python Developer', city='Kochi', location='Kochi, Kerala', jobmode='Remote',
                               about='Django and Node.js services', company_type='Product-based')
        self.nurse = self.add('Staff Nurse', city='Bangalore', location='Bangalore', about='Patient care on the ward')
        self.manager = self.add('Office Manager', city='Thrissur', location='Thrissur',
                                about='Helps the Python team and does HR work', employer=self.other_employer)
        cache.clear()

    def add(self, title, employer=None, **data):
        return Jobs.objects.create(title=title, experience='1', employer=employer or self.employer, **data)

    def find(self, text='', **params):
        response = self.client.get(SEARCH, {'search': text, **params})
        self.assertEqual(response.status_code, 200, response.content)
        self.corrected = response.json()['corrected']
        return [job['title'] for job in response.json()['results']]

    def test_spelling_mistakes(self):
        for typed, meant in (('pyhton develper', 'python developer'), ('Pythn', 'python'),
                             ('kohci', 'kochi')):
            self.assertEqual((self.find(typed)[0], self.corrected['search']), ('Python Developer', meant), typed)
        self.assertEqual((self.find(location='Thrisur'), self.corrected['location']), (['Office Manager'], 'thrissur'))
        self.find('python')
        self.assertEqual(self.corrected, {'search': None, 'location': None})

    def test_real_words_are_not_changed(self):
        self.add('JavaScript Engineer')
        self.add('Sales Executive')
        cache.clear()
        for word in ('java', 'salem', 'golang', 'mumbai', 'zzzzzz', 'nurze'):
            self.assertEqual((self.find(word), self.corrected['search']), ([], None), word)

    def test_word_forms_and_other_names(self):
        for text in ('developing', 'python programmer', 'nodejs', 'node js', 'work from home', 'cochin',
                     'python kochi remote', 'jobs in kochi', 'product based company', 'emp1 python'):
            self.assertEqual(self.find(text), ['Python Developer'], text)
        self.assertEqual(self.find('Bengaluru nursing'), ['Staff Nurse'])
        self.assertEqual(self.find('human resources'), ['Office Manager'])
        self.assertEqual(self.find(location='Bengaluru'), ['Staff Nurse'])
        self.assertEqual(self.find('python', location='kochi kerala'), ['Python Developer'])
        self.assertEqual(self.find('python nurse'), [])
        self.assertEqual(self.find('pyth'), ['Python Developer', 'Office Manager'])

    def test_indian_cities_and_job_words(self):
        for title, city, text in (
                ('Customer Support Executive', 'Vizag', 'customer care visakhapatnam'), ('Chef', 'Trichy', 'cook tiruchirappalli'),
                ('Front Office Staff', 'New Delhi', 'receptionist delhi'), ('Office Admin', 'Ooty', 'administrator ooty'),
                ('Salesman', 'Baroda', 'sales vadodara'), ('Tele Caller', 'Pune', 'telecalling poona')):
            self.add(title, city=city, about='MS Excel')
            self.assertEqual(self.find(text), [title], text)
        self.assertEqual(len(self.find('excel')), 6)

    def test_best_match_first_unless_another_order_is_chosen(self):
        self.assertEqual(self.find('python'), ['Python Developer', 'Office Manager'])
        self.assertEqual(self.find('python', sort_by='latest'), ['Office Manager', 'Python Developer'])
        self.assertEqual(len(self.find('jobs')), 3)

    def test_strange_input_is_harmless(self):
        for text in ('%', '_', "'; drop table", '\\', '(((', 'a' * 5000, 'x ' * 500, '\u0d1c\u0d4b\u0d32\u0d3f', '+++'):
            self.find(text)
            self.find(location=text)
        self.assertEqual(self.find('c%'), [])

    def test_words_follow_changes(self):
        self.job = self.nurse
        self.job.title = 'Welder'
        self.job.save(update_fields=['title'])
        self.assertEqual(self.find('welder'), ['Welder'])
        self.emp_user.full_name = 'Zentrix Labs'
        self.emp_user.save()
        self.assertEqual(set(self.find('zentrix')), {'Welder', 'Python Developer'})
        self.api(self.emp_user).put('/api/account/employer/profile/update/', {'company_type': 'Service-based'})
        self.assertIn('Welder', self.find('service based'))
        Jobs.objects.update(search_text='')
        call_command('rebuild_search', verbosity=0, stdout=StringIO())
        self.assertEqual(self.find('welder'), ['Welder'])

    def test_search_words_are_not_sent(self):
        api = self.api(self.cand_user)
        for url in (SEARCH, '/api/empjob/getAlljobs/', f'/api/empjob/getjobs/detail/{self.python.id}/', FOR_YOU):
            self.assertNotIn(b'search_text', api.get(url).content, url)

    def test_suggestions_forgive_mistakes(self):
        values = [item['value'] for item in self.client.get('/api/empjob/autocomplete/', {'q': 'pyhton'}).json()]
        self.assertEqual(values[0], 'Python Developer')

    def test_jobs_for_a_candidate(self):
        api = self.api(self.cand_user)
        self.assertEqual(api.get(FOR_YOU).json(), [])
        self.candidate.skills = 'Python, NodeJS, Communication, Cooking'
        self.candidate.save()
        jobs = api.get(FOR_YOU).json()
        self.assertEqual([(job['title'], job['matched_skills']) for job in jobs],
                         [('Python Developer', ['Python', 'NodeJS']), ('Office Manager', ['Python'])])
        ApplyedJobs.objects.create(candidate=self.candidate, job=self.python)
        Jobs.objects.filter(id=self.manager.id).update(applyBefore=date(2020, 1, 1))
        self.assertEqual(api.get(FOR_YOU).json(), [])
        self.assertEqual(self.api(self.emp_user).get(FOR_YOU).status_code, 403)
        self.assertEqual(self.client.get(FOR_YOU).status_code, 401)

    def test_distance_counts_mistakes(self):
        for a, b, mistakes in (('python', 'pyhton', 1), ('nurse', 'nurse', 0), ('kochi', 'koch', 1), ('ab', 'cd', 2)):
            self.assertEqual(search.distance(a, b), mistakes)
