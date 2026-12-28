import re
from unittest import mock

from django.core import mail
from django.test import TestCase

from user_account.models import User
from .base import PortalData

URL = '/api/account/'


class AccountTests(PortalData, TestCase):
    def post(self, path, **data):
        return self.api().post(URL + path, data, format='json')

    def last_code(self):
        return re.search(r'OTP is (\d+)', mail.outbox[-1].body).group(1)

    def wrong_code(self):
        return '000000' if self.last_code() != '000000' else '111111'

    def password_is(self, password, user=None):
        return User.objects.get(pk=(user or self.cand_user).pk).check_password(password)

    def reset_token(self):
        self.assertEqual(self.post('forgot_pass/', email=self.cand_user.email).status_code, 200)
        response = self.post('verify-otp/', email=self.cand_user.email, otp=self.last_code())
        self.assertEqual(response.status_code, 200)
        return response.data['reset_token']

    def test_reset_needs_a_token(self):
        for extra in ({}, {'reset_token': 'guess'}, {'reset_token': None}, {'reset_token': ['x']}):
            response = self.post('reset_password/', email=self.cand_user.email, password='Hacked-1', **extra)
            self.assertEqual(response.status_code, 400, extra)
        self.assertTrue(self.password_is('Old-pass-1'))

    def test_reset_flow_and_token_is_single_use(self):
        token = self.reset_token()
        data = {'email': self.cand_user.email, 'reset_token': token}
        self.assertEqual(self.post('reset_password/', password='New-pass-1', **data).status_code, 200)
        self.assertTrue(self.password_is('New-pass-1'))
        self.assertEqual(self.post('reset_password/', password='Again-1', **data).status_code, 400)
        self.assertTrue(self.password_is('New-pass-1'))

    def test_admin_can_reset_a_forgotten_password(self):
        email = self.admin.email
        self.assertEqual(self.post('forgot_pass/', email=email).status_code, 200)
        self.assertEqual(mail.outbox[-1].to, [email])
        token = self.post('verify-otp/', email=email, otp=self.last_code()).data['reset_token']
        self.assertEqual(
            self.post('reset_password/', email=email, password='New-admin-1', reset_token=token).status_code, 200)
        self.assertEqual(self.post('admin/login/', email=email, password='Admin-pass-1').status_code, 400)
        self.assertEqual(self.post('admin/login/', email=email, password='New-admin-1').status_code, 200)

    def test_token_cannot_reset_someone_else(self):
        token = self.reset_token()
        response = self.post('reset_password/', email=self.admin.email, password='Hacked-1', reset_token=token)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.password_is('Admin-pass-1', self.admin))

    def test_code_is_locked_after_five_wrong_attempts(self):
        self.post('forgot_pass/', email=self.cand_user.email)
        for _ in range(5):
            self.assertEqual(self.post('verify-otp/', email=self.cand_user.email, otp=self.wrong_code()).status_code, 400)
        response = self.post('verify-otp/', email=self.cand_user.email, otp=self.last_code())
        self.assertEqual(response.status_code, 400)

    def test_code_is_single_use(self):
        self.reset_token()
        response = self.post('verify-otp/', email=self.cand_user.email, otp=self.last_code())
        self.assertEqual(response.status_code, 400)

    def test_code_expires(self):
        with mock.patch('user_account.otp.TTL', 0):
            self.post('forgot_pass/', email=self.cand_user.email)
        response = self.post('verify-otp/', email=self.cand_user.email, otp=self.last_code())
        self.assertEqual(response.status_code, 400)

    def test_number_of_codes_sent_is_limited(self):
        for _ in range(8):
            self.post('resend-otp/', email=self.cand_user.email)
        self.assertEqual(len(mail.outbox), 5)

    def test_code_is_not_logged_or_returned(self):
        with self.assertLogs('user_account', 'DEBUG') as logs:
            self.reset_token()
        self.assertNotIn(self.last_code(), ' '.join(logs.output))
        response = self.api(self.cand_user).get(URL + 'user/details')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('otp', response.data['data'])

    def test_signup_activates_but_gives_no_reset_token(self):
        self.post('cand_register/', full_name='New', email='new@example.com', password='New-pass-1')
        response = self.post('verify-otp/', email='new@example.com', otp=self.last_code())
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('reset_token', response.data)
        self.assertTrue(User.objects.get(email='new@example.com').is_active)

    def test_blocked_user_cannot_reactivate_with_a_code(self):
        User.objects.filter(pk=self.cand_user.pk).update(is_active=False, is_email_verified=True)
        self.post('resend-otp/', email=self.cand_user.email)
        self.post('verify-otp/', email=self.cand_user.email, otp=self.last_code())
        self.assertFalse(User.objects.get(pk=self.cand_user.pk).is_active)

    def test_employer_cannot_approve_themselves(self):
        self.employer.is_approved_by_admin = False
        self.employer.save()
        response = self.api(self.emp_user).post(
            URL + 'user/emp_profile_creation/', {
                'is_approved_by_admin': True, 'industry': 'IT', 'company_type': 'Startup', 'phone': '9876543210',
                'headquarters': 'Kochi', 'address': 'MG Road', 'about': 'Software'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.employer.refresh_from_db()
        self.assertEqual(self.employer.industry, 'IT')
        self.assertFalse(self.employer.is_approved_by_admin)
