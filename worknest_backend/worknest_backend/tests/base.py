from django.core.cache import cache
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from Empjob.models import ApplyedJobs, Approvals, Jobs
from chat.models import ChatMessage, ChatRoom, Notifications
from user_account.models import Candidate, Employer, User


class PortalData:
    """Two employers and two candidates; only the first pair is connected."""

    def setUp(self):
        super().setUp()
        cache.clear()
        # Unused user, so user ids and profile ids never line up by accident.
        self.make_user('filler', None)
        self.emp_user, self.other_emp_user = (
            self.make_user(n, 'employer') for n in ('emp1', 'emp2'))
        self.cand_user, self.other_cand_user = (
            self.make_user(n, 'candidate') for n in ('cand1', 'cand2'))
        self.employer = Employer.objects.create(user=self.emp_user, is_approved_by_admin=True, completed=True)
        self.other_employer = Employer.objects.create(user=self.other_emp_user, is_approved_by_admin=True, completed=True)
        self.candidate = Candidate.objects.create(user=self.cand_user, phone=9876543210, completed=True)
        self.other_candidate = Candidate.objects.create(user=self.other_cand_user, completed=True)
        self.admin = User.objects.create_superuser('Admin', 'admin@example.com', 'Admin-pass-1')
        self.job = Jobs.objects.create(title='Dev', experience='1', employer=self.employer)
        # Saving an application also creates its Approvals row (signal).
        self.application = ApplyedJobs.objects.create(candidate=self.candidate, job=self.job)
        self.approval = Approvals.objects.get(candidate=self.candidate, employer=self.employer)
        self.room = ChatRoom.objects.create(candidate=self.candidate, employer=self.employer)
        self.message = ChatMessage.objects.create(
            chatroom=self.room, message='private', sendername='cand1', se_id=self.cand_user.id)
        Notifications.objects.create(user=self.cand_user, message='cand1 only')

    def make_user(self, name, user_type):
        user = User.objects.create_user(name, f'{name}@example.com', 'Old-pass-1')
        user.user_type = user_type
        user.save()
        return user

    def token(self, user):
        return str(AccessToken.for_user(user))

    def api(self, user=None):
        client = APIClient(raise_request_exception=False)
        if user:
            client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.token(user)}')
        return client
