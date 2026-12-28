import io
import shutil
import tempfile
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework_simplejwt.tokens import RefreshToken

from user_account import files, limits
from user_account.models import Candidate, Education, Employer, User
from .base import PortalData

ACCOUNT = '/api/account/'
PDF = b'%PDF-1.4 test resume'


def picture(name='me.png', kind='PNG'):
    data = io.BytesIO()
    Image.new('RGB', (4, 4)).save(data, kind)
    return SimpleUploadedFile(name, data.getvalue(), 'image/png')


class PageTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        # Django 4.2 cannot copy template contexts on Python 3.14; these tests do not need them.
        patcher = mock.patch('django.test.client.store_rendered_templates', lambda *args, **kwargs: None)
        patcher.start()
        self.addCleanup(patcher.stop)


class LoginTests(PageTests):
    def login(self, password, email='cand1@example.com', path='candidatelogin/', **extra):
        return self.api().post(ACCOUNT + path, {'email': email, 'password': password}, format='json', **extra)

    def unapprove(self):
        Employer.objects.filter(id=self.employer.id).update(is_approved_by_admin=False)

    def test_guessing_is_stopped_on_every_login(self):
        for path, email, password in (
                ('candidatelogin/', 'cand1@example.com', 'Old-pass-1'), ('Emplogin/', 'emp1@example.com', 'Old-pass-1'),
                ('admin/login/', 'admin@example.com', 'Admin-pass-1'), ('token/', 'cand2@example.com', 'Old-pass-1')):
            for _ in range(limits.TRIES_PER_ACCOUNT):
                self.assertNotEqual(self.login('wrong', email, path).status_code, 429, path)
            blocked = self.login(password, email.upper() if path == 'token/' else email, path)
            self.assertEqual(blocked.status_code, 429, path)
            self.assertIn('wait 15 minutes', blocked.data['message'])

    def test_a_good_login_resets_the_count_and_others_are_not_locked(self):
        for _ in range(3):
            for _ in range(limits.TRIES_PER_ACCOUNT - 1):
                self.login('wrong')
            self.assertIn('access_token', self.login('Old-pass-1').data)
        for _ in range(9):
            self.login('wrong')
        self.assertIn('access_token', self.login('Old-pass-1', 'cand2@example.com').data)
        self.assertIn('access_token', self.login('Old-pass-1', REMOTE_ADDR='10.0.0.9').data)

    def test_a_faked_address_does_not_help(self):
        codes = [self.login('wrong', HTTP_X_FORWARDED_FOR=f'9.9.9.{i}').status_code for i in range(7)]
        self.assertEqual(codes[-1], 429)

    def test_one_address_cannot_try_many_accounts(self):
        with mock.patch.object(limits, 'FAILURES_PER_ADDRESS', 3):
            codes = [self.login('wrong', f'nobody{i}@example.com').status_code for i in range(4)]
        self.assertEqual((codes[2] == 429, codes[3]), (False, 429))

    def test_login_works_when_the_cache_is_down(self):
        with mock.patch('user_account.limits.cache.get', side_effect=OSError), \
                mock.patch('user_account.limits._count', side_effect=OSError), self.assertLogs('user_account.limits'):
            self.assertIn('access_token', self.login('Old-pass-1').data)

    def test_django_admin_login_is_limited(self):
        data = {'username': 'admin@example.com', 'password': 'wrong'}
        codes = [self.client.post('/admin/login/', data).status_code for _ in range(6)]
        self.assertEqual(codes, [200] * 5 + [429])
        good = {**data, 'password': 'Admin-pass-1'}
        self.assertEqual(self.client.post('/admin/login/', good, REMOTE_ADDR='10.0.0.9').status_code, 302)

    def test_mails_per_address_are_limited(self):
        with mock.patch.object(limits, 'MAILS_PER_ADDRESS', 2):
            codes = [self.api().post(ACCOUNT + p, {'email': 'x@example.com'}, format='json').status_code
                     for p in ('forgot_pass/', 'cand_register/', 'resend-otp/')]
        self.assertEqual(codes[-1], 429)

    def test_basic_login_header_is_not_accepted(self):
        import base64
        header = 'Basic ' + base64.b64encode(b'cand1@example.com:Old-pass-1').decode()
        self.assertEqual(self.api().get(ACCOUNT + 'user/details', HTTP_AUTHORIZATION=header).status_code, 401)

    def test_unapproved_employer_gets_no_token(self):
        self.assertIn('access', self.login('Old-pass-1', 'emp1@example.com', 'token/').data)
        refresh = str(RefreshToken.for_user(self.emp_user))
        self.unapprove()
        self.assertEqual(self.login('Old-pass-1', 'emp1@example.com', 'token/').status_code, 401)
        self.assertEqual(self.api().post(ACCOUNT + 'token/refresh/', {'refresh': refresh}, format='json').status_code, 401)
        self.assertIn('access', self.login('Admin-pass-1', 'admin@example.com', 'token/').data)

    def test_unapproved_employer_cannot_post_a_job(self):
        self.unapprove()
        response = self.api(self.emp_user).post('/api/empjob/postjob/', {'title': 'T'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertIn('approval', response.data['error'])

    def test_old_blocked_accounts_stay_blocked(self):
        def code_unblocks(user):
            User.objects.filter(pk=user.pk).update(is_active=False, is_email_verified=False)
            with mock.patch('user_account.otp.use_code', return_value=True):
                self.api().post(ACCOUNT + 'verify-otp/', {'email': user.email, 'otp': '123456'}, format='json')
            return User.objects.get(pk=user.pk).is_active

        self.assertFalse(code_unblocks(self.emp_user))  # approved once
        Candidate.objects.filter(user=self.other_cand_user).update(completed=False)
        self.assertTrue(code_unblocks(self.other_cand_user))  # a sign-up waiting for its code
        RefreshToken.for_user(self.cand_user)  # logged in once
        self.assertFalse(code_unblocks(self.cand_user))

    def test_blocking_marks_the_account_as_used(self):
        from Dashbord.api.views import StatusView
        from rest_framework.test import APIRequestFactory, force_authenticate
        request = APIRequestFactory().post('/', {'id': self.other_candidate.id, 'action': 'block', 'type': 'candidate'}, format='json')
        force_authenticate(request, self.admin)
        self.assertEqual(StatusView.as_view()(request).status_code, 200)
        user = User.objects.get(pk=self.other_cand_user.pk)
        self.assertEqual((user.is_active, user.is_email_verified), (False, True))


class FileTests(PageTests):
    def setUp(self):
        super().setUp()
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        setting = override_settings(MEDIA_ROOT=folder)
        setting.enable()
        self.addCleanup(setting.disable)

    def update(self, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.api(self.cand_user).put(ACCOUNT + 'profile/update/', data, format='multipart')

    def upload(self, name='cv.pdf', content=PDF):
        return self.update(resume=SimpleUploadedFile(name, content, 'application/pdf'))

    def link(self, user=None):
        return self.api(user or self.cand_user).get('/api/empjob/profile/').data['data']['resume']

    def body(self, response):
        return b''.join(response.streaming_content)

    def test_resume_opens_only_through_its_link(self):
        self.assertEqual(self.upload().status_code, 200)
        self.candidate.refresh_from_db()
        name = self.candidate.resume.name
        for address in (f'/media/{name}', f'/api/empjob/media/{name}', f'/media/profile_pic/../{name}',
                        f'/media/profile_pic/%2e%2e/{name}', f'/media/profile_pic%5C..%5C{name}', f'/media/{name.upper()}'):
            self.assertEqual(self.client.get(address).status_code, 404, address)
        link = self.link()
        self.assertTrue(link.startswith('/api/account/resume/') and link.endswith('/cv.pdf'), link)
        response = self.client.get(link)
        self.assertEqual((response.status_code, response['Content-Type'], self.body(response)), (200, 'application/pdf', PDF))
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(self.client.get(link.replace('resume/', 'resume/x')).status_code, 404)
        with mock.patch.object(files, 'RESUME_LINK_AGE', -1):
            self.assertEqual(self.client.get(link).status_code, 410)

    def test_every_place_that_shows_a_resume_gives_a_link(self):
        self.upload()
        for user, address in ((self.cand_user, ACCOUNT + 'user/details'), (self.cand_user, ACCOUNT + 'current_user/'),
                              (self.cand_user, '/api/empjob/profile/'), (self.emp_user, '/api/empjob/getApplicationjobs/')):
            response = self.api(user).get(address)
            self.assertEqual(response.status_code, 200, address)
            self.assertNotIn('resumes/', response.content.decode(), address)
            self.assertIn('/api/account/resume/', response.content.decode(), address)

    def test_only_real_pdf_resumes_are_accepted(self):
        for name, content in (('cv.pdf', b'<html>hi</html>'), ('cv.html', PDF), ('cv.pdf', PDF + b'0' * files.MAX_SIZE)):
            response = self.upload(name, content)
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.data['message'].startswith('The resume must'), response.data)

    def test_replaced_resume_is_removed_and_its_link_stops(self):
        self.upload()
        old_link = self.link()
        old = Candidate.objects.get(pk=self.candidate.pk).resume
        self.upload('new.pdf')
        self.assertFalse(old.storage.exists(old.name))
        self.assertEqual(self.client.get(old_link).status_code, 404)
        response = self.client.get(self.link())
        self.assertEqual(self.body(response), PDF)

    def test_pictures_are_checked_and_stay_public(self):
        self.assertEqual(self.update(profile_pic=picture()).status_code, 200)
        login = self.api().post(ACCOUNT + 'candidatelogin/', {'email': 'cand1@example.com', 'password': 'Old-pass-1'})
        shown = self.client.get(login.data['user_data']['profile_pic'])
        self.assertEqual(shown.status_code, 200)
        shown.close()
        self.assertEqual(self.update(profile_pic=picture('me.bmp', 'BMP')).status_code, 400)
        employer = self.api(self.emp_user)
        url = ACCOUNT + 'employer/profile/update/'
        fake = SimpleUploadedFile('logo.png', b'<script>', 'image/png')
        self.assertEqual(employer.put(url, {'profile_pic': fake}, format='multipart').status_code, 400)
        self.assertEqual(employer.put(url, {'phone': 'abc'}, format='multipart').status_code, 400)
        good = employer.put(url, {'profile_pic': picture(), 'phone': '', 'about': 'Hi'}, format='multipart')
        self.assertEqual((good.status_code, good.data['data']['about']), (200, 'Hi'))

    def test_education_that_is_not_sent_is_kept(self):
        self.update(college='MIT', mark='81.5', completed='2020-05-01')
        self.assertEqual(self.update(place='Kochi').status_code, 200)
        education = Education.objects.get(user=self.cand_user)
        self.assertEqual((education.college, education.mark), ('MIT', 81.5))
        bad = self.update(place='Delhi', mark='good')
        self.assertEqual((bad.status_code, isinstance(bad.data['message'], str)), (400, True))
        self.assertEqual(Candidate.objects.get(pk=self.candidate.pk).place, 'Kochi')
