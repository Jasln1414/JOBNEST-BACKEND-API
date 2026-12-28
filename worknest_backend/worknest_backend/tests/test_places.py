from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from Empjob import places
from Empjob.models import Jobs

from .base import PortalData

SEARCH = '/api/empjob/search/'
TAMPA = {'lat': 27.95, 'lng': -82.46}


class FindPlaceTests(SimpleTestCase):
    def test_ways_to_write_a_place(self):
        for text, name in {
            'Tampa': 'Tampa, Florida', 'TAMPA': 'Tampa, Florida', 'tampa fl': 'Tampa, Florida', 'Tampa, FL 33602': 'Tampa, Florida',
            'Tampa, Florida, USA': 'Tampa, Florida', '100 Main Street, Tampa, FL': 'Tampa, Florida',
            'Tampa, United States': 'Tampa, Florida', 'Saint Petersburg, FL': 'St. Petersburg, Florida',
            'New York': 'New York City, New York', 'New York, NY': 'New York City, New York', 'nyc': 'New York City, New York',
            'Washington, DC': 'Washington, District of Columbia', 'Brandon, MS': 'Brandon, Mississippi',
            'Fort Worth TX': 'Fort Worth, Texas', 'Florida': 'Florida', 'FL': 'Florida', 'Texas, USA': 'Texas',
            'Kochi, Kerala': 'Kochi, Kerala', 'Infopark, Cochin': 'Kochi, Kerala', 'kochi kerala india': 'Kochi, Kerala',
            'Bangalore': 'Bengaluru, Karnataka', 'New Delhi': 'Delhi, Delhi', 'Kerala': 'Kerala',
        }.items():
            place = places.find(text)
            self.assertEqual(place and place.name, name, text)

    def test_what_is_not_a_place(self):
        for text in (None, '', ' , ', 'Remote', 'Work from home', 'India', 'USA', '12345', 'zzzz', '%_\\', 'x' * 500):
            self.assertIsNone(places.find(text), text)

    def test_a_city_in_the_wrong_state_is_not_guessed(self):
        self.assertEqual(places.find('Kochi, Florida').name, 'Florida')

    def test_nearest_city(self):
        self.assertEqual(places.nearest(27.95, -82.46).name, 'Tampa, Florida')
        self.assertEqual(places.nearest(9.93, 76.27).city, 'Kochi')
        self.assertIsNone(places.nearest(0, 0))

    def test_suggestions(self):
        self.assertEqual(places.suggest('tamp')[0], 'Tampa, Florida')
        self.assertEqual(places.suggest('tampa fl'), ['Tampa, Florida'])
        self.assertEqual(places.suggest('t'), [])


class NearbyJobTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.job.delete()
        for title, location in (
                ('Tampa job', 'TAMPA'), ('Brandon job', 'Brandon, FL'), ('Orlando job', 'Orlando, Florida'),
                ('Austin job', 'Austin, TX'), ('Kochi job', 'Kochi, Kerala'), ('Home job', 'Remote')):
            self.add(title, location)
        cache.clear()

    def add(self, title, location, **data):
        return Jobs.objects.create(title=title, location=location, experience='1', employer=self.employer, **data)

    def find(self, **params):
        response = self.client.get(SEARCH, params)
        self.assertEqual(response.status_code, 200, response.content)
        self.data = response.json()
        return [job['title'] for job in self.data['results']]

    def test_a_new_job_gets_its_place(self):
        job = Jobs.objects.get(title='Tampa job')
        self.assertEqual((job.city, job.state, job.country), ('Tampa', 'Florida', 'USA'))
        self.assertAlmostEqual(job.latitude, 27.9475, 3)
        self.assertIsNone(Jobs.objects.get(title='Home job').latitude)

    def test_the_position_of_the_employer_is_kept(self):
        job = self.add('Exact', 'Tampa, FL', latitude=28.05, longitude=-82.4)
        self.assertEqual((job.latitude, job.longitude, job.city), (28.05, -82.4, 'Tampa'))

    def test_jobs_near_me(self):
        self.assertEqual(self.find(**TAMPA, radius=50), ['Tampa job', 'Brandon job'])
        self.assertEqual(self.data['around'], 'Tampa, Florida')
        self.assertLess(self.data['results'][0]['distance_km'], 2)
        self.assertAlmostEqual(self.data['results'][1]['distance_km'], 17, delta=2)
        self.assertEqual(self.find(**TAMPA, radius=10), ['Tampa job'])
        self.assertEqual(self.find(**TAMPA, radius=200), ['Tampa job', 'Brandon job', 'Orlando job'])

    def test_a_typed_city_with_a_distance(self):
        for text in ('Tampa', 'tampa fl', 'Tampa, Florida'):
            self.assertEqual(self.find(location=text, radius=50), ['Tampa job', 'Brandon job'], text)
            self.assertEqual(self.data['around'], 'Tampa, Florida')
        # No job is in Riverview itself, but two are close
        self.assertEqual(set(self.find(location='Riverview, FL', radius=50)), {'Tampa job', 'Brandon job'})
        self.assertEqual(self.find(search='brandon', location='Tampa', radius=50), ['Brandon job'])
        self.assertEqual(self.find(location='Zzzz', radius=50), [])

    def test_a_job_that_names_the_city_without_a_position_is_kept(self):
        Jobs.objects.filter(title='Tampa job').update(latitude=None, longitude=None)
        self.assertEqual(self.find(location='Tampa', radius=50), ['Brandon job', 'Tampa job'])

    def test_city_and_state_without_a_distance(self):
        self.assertEqual(self.find(location='Tampa FL'), ['Tampa job'])
        self.assertIsNone(self.data['around'])
        for text in ('Florida', 'FL'):
            self.assertEqual(set(self.find(location=text, radius=50)), {'Tampa job', 'Brandon job', 'Orlando job'}, text)
        self.assertEqual(self.find(search='kochi india'), ['Kochi job'])
        self.assertEqual(self.find(search='tampa india'), [])

    def test_a_real_city_is_not_corrected_to_another(self):
        self.add('Other job', 'Brendon')
        Jobs.objects.filter(title='Brandon job').delete()
        cache.clear()
        self.assertEqual((self.find(location='Brandon'), self.data['corrected']['location']), ([], None))

    def test_a_moved_job_gets_its_new_place(self):
        job = Jobs.objects.get(title='Tampa job')
        edit = lambda **data: self.api(self.emp_user).post('/api/empjob/editJob/', {'jobId': job.id, **data})
        self.assertEqual(edit(location='Miami, FL').status_code, 200)
        job.refresh_from_db()
        self.assertEqual((job.city, round(job.latitude)), ('Miami', 26))
        self.assertEqual(edit(lpa='$20-$30/hour').status_code, 200)
        job.refresh_from_db()
        self.assertEqual((job.lpa, job.city, round(job.latitude)), ('$20-$30/hour', 'Miami', 26))
        edit(location='Remote')
        job.refresh_from_db()
        self.assertEqual((job.latitude, job.city), (None, None))

    def test_older_jobs_are_placed(self):
        Jobs.objects.update(latitude=None, longitude=None, city=None, state=None, country='India')
        out = StringIO()
        call_command('place_jobs', stdout=out)
        self.assertIn('5 of 6', out.getvalue())
        self.assertIn('Remote', out.getvalue())
        self.assertEqual(Jobs.objects.get(title='Tampa job').country, 'USA')

    def test_city_suggestions(self):
        values = lambda text, **more: [s['value'] for s in self.client.get('/api/empjob/autocomplete/', {'q': text, **more}).json()
                                       if s['type'] == 'location']
        self.assertEqual(values('river'), [])  # no job there
        self.assertIn('Riverside, California', values('river', cities=1))  # for the employer
        self.add('Second Tampa job', 'Tampa, FL')
        self.assertEqual(values('tampa'), ['Tampa, Florida'])
        self.assertEqual(values('florida'), ['Brandon, Florida', 'Orlando, Florida', 'Tampa, Florida'])
        # A new job adds its place, a closed job takes it away
        job = self.add('River job', 'Riverview, FL')
        self.assertEqual(values('river'), ['Riverview, Florida'])
        job.active = False
        job.save()
        self.assertEqual(values('river'), [])
        tampa = [s['value'] for s in self.client.get('/api/empjob/autocomplete/', {'q': 'tamp', 'cities': 1}).json() if s['type'] == 'location']
        self.assertEqual(tampa.count('Tampa, Florida'), 1)
        self.assertNotIn('TAMPA', tampa)
