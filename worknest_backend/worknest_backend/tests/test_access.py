from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from Empjob.models import Jobs
from Interview.models import InterviewShedule
from chat.models import ChatMessage, Notifications
from .base import PortalData


class AccessTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.interview = InterviewShedule.objects.create(
            candidate=self.candidate, employer=self.employer, job=self.job,
            date=timezone.now() + timedelta(days=1))

    def assertDenied(self, response, label=''):
        self.assertIn(response.status_code, (401, 403, 404), label)

    # ---- admin dashboard ----
    def test_admin_endpoints_are_admin_only(self):
        gets = ['clist/', 'elist/', f'candidate/{self.candidate.id}/', f'employer/{self.employer.id}/',
                'admin/jobs/', f'admin/job/{self.job.id}/']
        for user in (None, self.cand_user, self.emp_user):
            for path in gets:
                self.assertDenied(self.api(user).get('/dashboard/' + path), f'{user} {path}')
            self.assertDenied(self.api(user).post(
                f'/dashboard/admin/jobs/{self.job.id}/moderate/', {'action': 'delete'}, format='json'))
            self.assertDenied(self.api(user).post(
                '/dashboard/api/employer/approval/', {'id': self.employer.id, 'action': 'reject'}, format='json'))
        self.assertTrue(Jobs.objects.filter(pk=self.job.pk).exists())
        for path in gets:
            self.assertEqual(self.api(self.admin).get('/dashboard/' + path).status_code, 200, path)
        self.assertEqual(self.api(self.admin).post(
            '/dashboard/api/employer/approval/', {'id': self.employer.id, 'action': 'approve'}, format='json').status_code, 200)
        self.assertEqual(self.api().get('/dashboard/home/').status_code, 200)

    # ---- jobs ----
    def test_only_the_owner_edits_a_job(self):
        data = {'jobId': self.job.id, 'title': 'Changed'}
        for user in (None, self.cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post('/api/empjob/editJob/', data, format='json'), user)
        self.job.refresh_from_db()
        self.assertEqual(self.job.title, 'Dev')
        self.assertEqual(self.api(self.emp_user).post('/api/empjob/editJob/', data, format='json').status_code, 200)
        self.job.refresh_from_db()
        self.assertEqual(self.job.title, 'Changed')

    def test_only_the_owner_sets_application_status(self):
        url = f'/api/empjob/applicationStatus/{self.job.id}/'
        data = {'status': 'Accepted', 'job_id': self.job.id, 'candidate_id': self.candidate.id}
        for user in (None, self.cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post(url, data, format='json'), user)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'Application Send')
        self.assertEqual(self.api(self.emp_user).post(url, data, format='json').status_code, 200)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'Accepted')

    # ---- chat approval ----
    def test_approval_is_visible_to_its_two_parties(self):
        url = f'/api/empjob/getApproval/{self.candidate.id}/{self.employer.id}/'
        for user in (self.other_cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).get(url), user)
        for user in (self.cand_user, self.emp_user):
            self.assertEqual(self.api(user).get(url).status_code, 200)

    def test_candidate_requests_and_employer_approves(self):
        url = f'/api/empjob/approveChat/{self.approval.id}/'
        for user in (self.cand_user, self.other_cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post(url, {'action': 'approved'}, format='json'), user)
        for user in (self.emp_user, self.other_cand_user):
            self.assertDenied(self.api(user).post(url, {'action': 'requested'}, format='json'), user)
        self.assertEqual(self.api(self.cand_user).post(url, {'action': 'requested', 'message': 'hi'}, format='json').status_code, 200)
        self.assertEqual(self.api(self.emp_user).post(url, {'action': 'approved'}, format='json').status_code, 200)
        self.approval.refresh_from_db()
        self.assertTrue(self.approval.is_approved)

    # ---- interviews ----
    def test_only_the_owner_schedules(self):
        data = {'candidate': self.candidate.id, 'job': self.job.id, 'application_id': self.application.id,
                'date': (timezone.now() + timedelta(days=3)).isoformat()}
        for user in (self.cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post('/api/interview/schedule/', data, format='json'), user)
        self.assertEqual(self.api(self.emp_user).post('/api/interview/schedule/', data, format='json').status_code, 201)

    def test_only_the_owner_cancels(self):
        url, data = '/api/interview/cancelApplication/', {'candidate_id': self.candidate.id, 'job_id': self.job.id}
        for user in (self.cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post(url, data, format='json'), user)
        self.assertEqual(self.api(self.emp_user).post(url, data, format='json').status_code, 200)

    def test_interview_results(self):
        url = f'/api/interview/status/{self.interview.id}/'
        for user in (self.cand_user, self.other_cand_user, self.other_emp_user):
            for action in ('Accepted', 'Rejected'):
                self.assertDenied(self.api(user).post(url, {'action': action}, format='json'), f'{user} {action}')
        for user in (self.other_cand_user, self.other_emp_user):
            for action in ('Completed', 'Missed'):
                self.assertDenied(self.api(user).post(url, {'action': action}, format='json'), f'{user} {action}')
        self.assertEqual(self.api(self.cand_user).post(url, {'action': 'Completed'}, format='json').status_code, 200)
        self.assertEqual(self.api(self.emp_user).post(url, {'action': 'Accepted'}, format='json').status_code, 200)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, 'Accepted')

    def test_attendance_and_link(self):
        join = f'/api/interview/interviewjoinstatus/{self.interview.id}/'
        link = f'/api/interview/link/{self.interview.id}/'
        self.assertEqual(self.api(self.cand_user).post(join).status_code, 409)  # a day early
        InterviewShedule.objects.filter(id=self.interview.id).update(date=timezone.now())
        for user in (self.other_cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post(join), user)
        for user in (self.cand_user, self.other_cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).post(link), user)
        self.interview.refresh_from_db()
        self.assertFalse(self.interview.attended)
        self.assertEqual(self.api(self.cand_user).post(join).status_code, 200)
        self.assertEqual(self.api(self.emp_user).post(join).status_code, 200)
        evil = {'link': 'https://evil.example.com/interview/1'}
        self.assertEqual(self.api(self.emp_user).post(link, evil, format='json').status_code, 200)
        message = Notifications.objects.filter(user=self.cand_user).first().message
        self.assertIn(f'/interview/{self.interview.id}', message)
        self.assertNotIn('evil', message)
        self.interview.refresh_from_db()
        self.assertTrue(self.interview.attended)

    # ---- chat over HTTP ----
    def test_only_participants_read_messages(self):
        path = f'{self.candidate.id}/{self.employer.id}/'
        for user in (None, self.other_cand_user, self.other_emp_user):
            self.assertDenied(self.api(user).get('/chat/messages/' + path), user)
            self.assertDenied(self.api(user).post('/chat/mark-read/' + path), user)
        self.message.refresh_from_db()
        self.assertFalse(self.message.is_read)
        for user in (self.cand_user, self.emp_user):
            self.assertEqual(len(self.api(user).get('/chat/messages/' + path).data), 1)
            self.assertEqual(self.api(user).post('/chat/mark-read/' + path).status_code, 200)

    def test_unread_count_is_always_your_own(self):
        url = '/chat/notifications/count/'
        # Asking for someone else's profile id must not return their messages.
        for user in (self.other_cand_user, self.other_emp_user):
            for victim in (self.candidate.id, self.employer.id):
                response = self.api(user).get(url, {'user_id': victim})
                self.assertEqual((response.status_code, response.data['unread_count']), (200, 0))
        self.assertEqual(self.api(self.emp_user).get(url, {'user_id': self.employer.id}).data['unread_count'], 1)
        self.assertEqual(self.api(self.cand_user).get(url, {'user_id': self.candidate.id}).data['unread_count'], 0)
