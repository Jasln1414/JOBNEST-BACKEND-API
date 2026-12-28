from datetime import timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from Empjob.models import Jobs
from tests.base import PortalData


class JobListTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        today = timezone.now().date()
        self.closed = Jobs.objects.create(
            title='Closed', experience='1', employer=self.employer, active=False)
        self.expired = Jobs.objects.create(
            title='Expired', experience='1', employer=self.employer, active=False,
            applyBefore=today - timedelta(days=1))

    def test_employer_sees_own_closed_jobs_after_open_ones(self):
        data = self.api(self.emp_user).get('/api/empjob/getjobs/').data['data']
        self.assertEqual(data[0]['title'], 'Dev')
        self.assertEqual({j['title'] for j in data}, {'Dev', 'Closed', 'Expired'})
        self.assertEqual(self.api(self.other_emp_user).get('/api/empjob/getjobs/').data['data'], [])

    def test_applicants_of_a_closed_job_stay_visible(self):
        Jobs.objects.filter(id=self.job.id).update(active=False)
        data = self.api(self.emp_user).get('/api/empjob/getApplicationjobs/').data['data']
        job = next(j for j in data if j['id'] == self.job.id)
        self.assertEqual(len(job['applications']), 1)

    def test_closed_job_can_be_reopened_but_expired_one_cannot(self):
        api = self.api(self.emp_user)
        url = '/api/empjob/getjobs/status/{}/'
        self.assertEqual(api.post(url.format(self.closed.id), {'action': 'activate'}).status_code, 200)
        self.closed.refresh_from_db()
        self.assertTrue(self.closed.active)
        response = api.post(url.format(self.expired.id), {'action': 'activate'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('later date', response.data['error'])
        admin = self.api(self.admin).post(
            f'/dashboard/admin/jobs/{self.expired.id}/moderate/', {'action': 'activate'})
        self.assertEqual(admin.status_code, 400)

    def test_edit_job_explains_what_is_wrong(self):
        response = self.api(self.emp_user).post(
            '/api/empjob/editJob/', {'jobId': self.job.id, 'title': 'x' * 61})
        self.assertEqual(response.status_code, 400)
        self.assertIn('title', response.data['message'])
        response = self.api(self.emp_user).post(
            '/api/empjob/editJob/', {'jobId': self.job.id, 'title': 'New', 'questions': [{'text': 'a'}, {}]}, format='json')
        self.assertEqual((response.status_code, response.data['title']), (200, 'New'))

    def test_admin_list_counts_applications(self):
        data = self.api(self.admin).get('/dashboard/admin/jobs/').data
        self.assertEqual({j['title']: j['applications_count'] for j in data}['Dev'], 1)

    def test_long_lists_do_not_query_once_per_job(self):
        for i in range(30):
            Jobs.objects.create(title=f'Job {i}', experience='1', employer=self.employer)
        for user, url in ((self.emp_user, '/api/empjob/getjobs/'),
                          (self.emp_user, '/api/empjob/getApplicationjobs/'),
                          (self.admin, '/dashboard/admin/jobs/')):
            with self.subTest(url), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.api(user).get(url).status_code, 200)
            self.assertLess(len(queries), 15)

    def test_location_is_suggested_when_city_is_empty(self):
        Jobs.objects.filter(id=self.job.id).update(location='Kochi, Kerala')
        data = self.api().get('/api/empjob/autocomplete/', {'q': 'koch'}).data
        self.assertIn({'type': 'location', 'value': 'Kochi, Kerala'}, data)

    def test_jobs_near_a_place(self):
        for title, lat, lng in (('Kochi job', 9.93, 76.27), ('Thrissur job', 10.53, 76.21), ('Chennai job', 13.08, 80.27)):
            Jobs.objects.create(title=title, experience='1', employer=self.employer, latitude=lat, longitude=lng)
        found = lambda radius: [job['title'] for job in self.api().get(
            '/api/empjob/search/', {'lat': 9.98, 'lng': 76.28, 'radius': radius}).data['results']]
        self.assertEqual(found(10), ['Kochi job'])
        self.assertEqual(found(100), ['Kochi job', 'Thrissur job'])

    def test_expired_jobs_are_closed_on_schedule(self):
        from backend.celery_app import app
        app.loader.import_default_modules()
        planned = {entry['task'] for entry in app.conf.beat_schedule.values()}
        self.assertEqual(planned, {'payment.tasks.expire_subscriptions', 'careers.tasks.expire_pro', 'Empjob.tasks.deactivate_expired_jobs'})
        self.assertLessEqual(planned, set(app.tasks))
        Jobs.objects.filter(id=self.expired.id).update(active=True, applyBefore=timezone.now().date() - timedelta(days=3))
        app.tasks['Empjob.tasks.deactivate_expired_jobs'].apply()
        self.expired.refresh_from_db()
        self.job.refresh_from_db()
        self.assertFalse(self.expired.active)
        self.assertTrue(self.job.active)
