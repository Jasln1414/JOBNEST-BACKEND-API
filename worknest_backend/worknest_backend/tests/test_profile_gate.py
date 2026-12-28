"""Candidates and employers can use the site only after completing their profile."""
from django.test import TestCase

from user_account.models import Candidate, Employer

from .base import PortalData


class ProfileGateTests(PortalData, TestCase):
    PAGES = {
        'candidate': ('/api/empjob/getAlljobs/', '/api/empjob/savedjobs/', '/api/interview/schedules/',
                      '/api/careers/skill-check/', '/chat/chats/'),
        'employer': ('/api/empjob/getjobs/', '/api/empjob/job-usage/', '/api/interview/schedules/',
                     '/api/payment/subscription/plans/', '/chat/chats/'),
    }

    def check(self, user, role, blocked):
        for url in self.PAGES[role]:
            response = self.api(user).get(url)
            if blocked:
                self.assertEqual(response.status_code, 403, url)
                self.assertEqual(response.data['detail'], 'Please complete your profile first.')
            else:
                self.assertNotEqual(response.status_code, 403, url)

    def test_candidate_is_blocked_until_the_profile_is_complete(self):
        Candidate.objects.filter(pk=self.candidate.pk).update(completed=False)
        self.check(self.cand_user, 'candidate', blocked=True)
        api = self.api(self.cand_user)
        self.assertEqual(api.post(f'/api/empjob/applyjob/{self.job.id}/').status_code, 403)
        self.assertIs(api.get('/api/account/user/details').data['user_data']['completed'], False)
        self.assertEqual(api.post('/api/account/user/profile_creation/', {}).status_code, 400)
        self.assertEqual(api.put('/api/account/profile/update/', {'place': 'Kochi'}).status_code, 400)
        self.check(self.cand_user, 'candidate', blocked=True)
        response = api.post('/api/account/user/profile_creation/', {
            'phone': '9876543210', 'place': 'Kochi', 'dob': '2000-01-01', 'Gender': 'Female', 'skills': 'Python',
            'education': 'BSc', 'specilization': 'CS', 'college': 'MIT'})
        self.assertIn(response.status_code, (200, 201), response.data)
        self.check(self.cand_user, 'candidate', blocked=False)

    def test_employer_is_blocked_until_the_profile_is_complete(self):
        Employer.objects.filter(pk=self.employer.pk).update(completed=False)
        self.check(self.emp_user, 'employer', blocked=True)
        api = self.api(self.emp_user)
        self.assertEqual(api.post('/api/empjob/postjob/', {}).status_code, 403)
        self.assertIs(api.get('/api/account/user/details').data['user_data']['completed'], False)
        url, form = '/api/account/user/emp_profile_creation/', {
            'phone': '9876543210', 'headquarters': 'Kochi', 'industry': 'IT', 'address': 'MG Road', 'about': 'Software'}
        response = api.post(url, {**form, 'completed': 'true'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('company type', response.data['message'])
        api.put('/api/account/employer/profile/update/', {'industry': 'IT'})  # a part of it is not enough either
        self.check(self.emp_user, 'employer', blocked=True)
        response = api.post(url, {**form, 'company_type': 'Service-based'})
        self.assertEqual(response.status_code, 200, response.data)
        self.check(self.emp_user, 'employer', blocked=False)

    def test_visitors_and_admins_are_not_affected(self):
        self.assertEqual(self.client.get('/api/empjob/search/').status_code, 200)
        self.assertEqual(self.client.get('/api/empjob/getAlljobs/').status_code, 401)
        self.assertNotEqual(self.api(self.admin).get('/chat/chats/').status_code, 403)
