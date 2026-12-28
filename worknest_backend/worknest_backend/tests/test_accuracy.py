"""Company type, search results, account safety and indexes."""
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework_simplejwt.tokens import RefreshToken

from Empjob.models import ApplyedJobs, Jobs
from payment.models import EmployerSubscription, SubscriptionPlan
from user_account.models import Candidate, Employer, User
from user_account.otp import new_reset_token

from .base import PortalData

ACCOUNT = '/api/account/'
SEARCH = '/api/empjob/search/'


class SearchTests(PortalData, TestCase):
    def add(self, title, **data):
        return Jobs.objects.create(title=title, experience='1', employer=self.employer, **data)

    def titles(self, url=SEARCH, **params):
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return [job['title'] for job in response.json()['results']]

    def test_product_based_means_the_company_said_so(self):
        self.add('Product', company_type='Product-based')
        self.add('Service', company_type='Service-based')
        self.assertEqual(self.titles('/api/empjob/product-based/'), ['Product'])
        self.assertEqual(self.titles(company_type='product-based'), ['Product'])
        self.assertEqual(self.titles(is_product_based='true'), ['Product'])
        self.assertEqual(set(self.titles(is_product_based='false')), {'Service', 'Dev'})  # Dev: not said
        self.assertIsNone(Employer().company_type)

    def test_jobs_follow_the_company_type(self):
        from datetime import timedelta
        from django.utils import timezone
        plan = SubscriptionPlan.objects.create(name='basic', description='x', price=1, job_limit=5)
        EmployerSubscription.objects.create(employer=self.employer, plan=plan, reference='r', status='active', job_limit=5,
                                            start_date=timezone.now(), end_date=timezone.now() + timedelta(days=5))
        api, url = self.api(self.emp_user), ACCOUNT + 'employer/profile/update/'
        self.assertEqual(api.put(url, {'company_type': 'Bank'}).status_code, 400)
        self.assertEqual(api.put(url, {'company_type': 'Product-based'}).status_code, 200)
        posted = api.post('/api/empjob/postjob/', {'title': 'New', 'experience': '1', 'questions': []}, format='json')
        self.assertEqual(posted.status_code, 201, posted.data)
        self.assertEqual(set(self.titles('/api/empjob/product-based/')), {'New', 'Dev'})
        api.put(url, {'company_type': 'Startup'})
        self.assertEqual(self.titles('/api/empjob/product-based/'), [])

    def test_closed_jobs_are_never_public(self):
        from datetime import date
        self.add('Old', applyBefore=date(2020, 1, 1))
        self.assertEqual(self.titles(include_expired='true'), ['Dev'])

    def test_pages_neither_repeat_nor_skip_jobs(self):
        for number in range(25):
            self.add(f'Job {number}')
        Jobs.objects.update(posteDate=self.job.posteDate)
        for sort in ('latest', 'oldest', 'title_asc', 'title_desc', 'distance', 'nonsense'):
            found = [title for page in (1, 2, 3) for title in self.titles(page=page, sort_by=sort)]
            self.assertEqual((len(found), len(set(found))), (26, 26), sort)

    def test_distance(self):
        self.add('Kochi', latitude=9.93, longitude=76.27)
        self.add('Thrissur', latitude=10.53, longitude=76.21)
        self.add('Fiji', latitude=-17.7, longitude=179.9)
        near = {'lat': 9.98, 'lng': 76.28}
        self.assertEqual(self.titles('/api/empjob/nearby/', **near), ['Kochi'])
        self.assertEqual(self.titles(**near, radius=100, sort_by='title_desc'), ['Thrissur', 'Kochi'])
        self.assertEqual(self.titles(**near, sort_by='distance'), ['Kochi', 'Thrissur', 'Fiji', 'Dev'])
        self.assertEqual(self.titles(lat=-17.7, lng=-179.9, radius=50), ['Fiji'])  # across the date line
        self.assertEqual(self.titles(lat=90, lng=0, radius=10), [])
        for bad in ({'lat': 'nan', 'lng': 1}, {'lat': 'x', 'lng': 1}, {'lat': 91, 'lng': 1}, {**near, 'radius': 'inf'}):
            self.assertEqual(self.client.get(SEARCH, bad).status_code, 400, bad)
        self.assertEqual(self.client.get('/api/empjob/nearby/').status_code, 400)

    def test_visitors_do_not_see_contact_details(self):
        Employer.objects.filter(pk=self.employer.pk).update(phone=9876500000)
        page = self.client.get(SEARCH).content.decode()
        self.assertNotIn('emp1@example.com', page)
        self.assertNotIn('9876500000', page)

    def test_lists_do_not_query_once_per_row(self):
        for number in range(12):
            job = self.add(f'Job {number}')
            user = self.make_user(f'c{number}', 'candidate')
            ApplyedJobs.objects.create(job=self.job, candidate=Candidate.objects.create(user=user, completed=True))
            self.api(self.cand_user).post(f'/api/empjob/savejob/{job.id}/', {'action': 'save'})
        for user, url in ((self.cand_user, '/api/empjob/getAlljobs/'), (self.cand_user, '/api/empjob/savedjobs/'),
                          (self.emp_user, '/api/empjob/getApplicationjobs/'), (self.admin, '/dashboard/clist/'),
                          (self.admin, '/dashboard/elist/'), (None, SEARCH)):
            with self.subTest(url), CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.api(user).get(url).status_code, 200)
            self.assertLess(len(queries), 12, url)

    def test_admin_application_report(self):
        data = self.api(self.admin).get('/dashboard/reports/application-stats/').data
        self.assertEqual(data, [{'job_id': self.job.id, 'job_title': 'Dev', 'company_name': 'emp1', 'application_count': 1}])


class AccountSafetyTests(PortalData, TestCase):
    def test_weak_passwords_are_refused(self):
        for url in ('cand_register/', 'employer/register/'):
            for weak in ('12345678', 'password', 'abc'):
                response = self.client.post(ACCOUNT + url, {'full_name': 'New', 'email': 'n@example.com', 'password': weak})
                self.assertEqual(response.status_code, 400)
                self.assertIn('password', response.json()['message'].lower())
        self.assertFalse(User.objects.filter(email='n@example.com').exists())

    def test_reset_signs_out_everywhere_and_keeps_the_token_after_a_weak_try(self):
        old, other = str(RefreshToken.for_user(self.cand_user)), str(RefreshToken.for_user(self.emp_user))
        data = {'email': self.cand_user.email, 'reset_token': new_reset_token(self.cand_user)}
        self.assertEqual(self.client.post(ACCOUNT + 'reset_password/', {**data, 'password': '12345678'}).status_code, 400)
        self.assertEqual(self.client.post(ACCOUNT + 'reset_password/', {**data, 'password': 'New-pass-77'}).status_code, 200)
        refresh = lambda token: self.client.post(self.refresh_url, {'refresh': token}).status_code
        self.assertEqual((refresh(old), refresh(other)), (401, 200))

    refresh_url = ACCOUNT + 'token/refresh/'

    def test_only_web_addresses_are_kept_as_links(self):
        for bad in ('javascript:alert(1)', 'data:text/html,x', 'JaVaScRiPt://x.com/%0aalert(1)', 'example'):
            self.assertEqual(self.api(self.cand_user).put(ACCOUNT + 'profile/update/', {'linkedin': bad}).status_code, 400, bad)
            self.assertEqual(self.api(self.emp_user).put(
                ACCOUNT + 'employer/profile/update/', {'website_link': bad}).status_code, 400, bad)
        self.assertEqual(self.api(self.cand_user).put(
            ACCOUNT + 'profile/update/', {'linkedin': 'https://www.linkedin.com/in/x'}).status_code, 200)

    def test_unverified_google_address_is_refused(self):
        for url in ('auth/employer/', 'auth/candidate/'):
            with patch('user_account.api.views.id_token.verify_oauth2_token',
                       return_value={'email': 'cand1@example.com', 'name': 'x', 'email_verified': False}):
                self.assertEqual(self.client.post(ACCOUNT + url, {'client_id': 't'}).status_code, 400)

    def test_chat_files_are_limited(self):
        def send(name, kind, size=10):
            return self.api(self.cand_user).post(self.upload_url, {'file': SimpleUploadedFile(name, b'x' * size, kind)})
        with patch('chat.api.views.cloudinary.uploader.upload', return_value={'secure_url': 'https://x'}) as upload:
            self.assertEqual(send('a.png', 'image/png').status_code, 200)
            self.assertNotIn('svg', upload.call_args.kwargs['allowed_formats'])
            self.assertEqual(send('a.png', 'image/png', 5 * 1024 * 1024 + 1).status_code, 400)
        self.assertEqual(send('a.html', 'text/html').status_code, 400)

    upload_url = '/chat/upload/'
