"""What changes when the site runs at a hosting service."""
from unittest import mock

import requests
from django.core.cache import cache
from django.core.mail import EmailMessage, get_connection, send_mail
from django.test import SimpleTestCase, TestCase, override_settings

BREVO = 'user_account.brevo.BrevoBackend'


@override_settings(EMAIL_BACKEND=BREVO, BREVO_API_KEY='key-1')
class BrevoTests(SimpleTestCase):
    def test_sends_over_https(self):
        with mock.patch('user_account.brevo.requests.post') as post:
            self.assertEqual(send_mail('Hi', 'Your OTP is 1', 'site@example.com', ['a@example.com']), 1)
        (url,), sent = post.call_args
        self.assertEqual((url, sent['headers']), ('https://api.brevo.com/v3/smtp/email', {'api-key': 'key-1'}))
        self.assertEqual(sent['json'], {'sender': {'name': 'WorkNest', 'email': 'site@example.com'},
                                        'to': [{'email': 'a@example.com'}], 'subject': 'Hi', 'textContent': 'Your OTP is 1'})

    def test_a_refused_email_is_reported(self):
        refused = requests.Response()
        refused.status_code, refused._content = 401, b'sender not valid'
        for result in ({'return_value': refused}, {'side_effect': requests.ConnectionError()}):
            with mock.patch('user_account.brevo.requests.post', **result), self.assertLogs('user_account.brevo'):
                with self.assertRaises(requests.RequestException):
                    send_mail('Hi', 'x', 'site@example.com', ['a@example.com'])
                quiet = get_connection(BREVO, fail_silently=True)
                self.assertEqual(quiet.send_messages([EmailMessage('Hi', 'x', 'site@example.com', ['a@example.com'])]), 0)


class BehindAProxyTests(TestCase):
    def setUp(self):
        cache.clear()

    def statuses(self):
        return [self.client.post('/api/account/candidatelogin/', {'email': 'x@example.com', 'password': 'wrong'},
                                 HTTP_X_REAL_IP=f'9.9.9.{i}').status_code for i in range(7)]

    def test_visitors_are_told_apart_only_when_the_header_is_trusted(self):
        self.assertEqual(self.statuses()[-1], 429)  # by default a visitor cannot fake an address
        cache.clear()
        with override_settings(CLIENT_IP_HEADER='X-Real-IP'):
            self.assertNotIn(429, self.statuses())

    @override_settings(SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'),
                       ALLOWED_HOSTS=['healthcheck.railway.app'])
    def test_health_check_works_without_https(self):
        host = {'HTTP_HOST': 'healthcheck.railway.app'}
        self.assertEqual(self.client.get('/health/', **host).status_code, 200)
        self.assertEqual(self.client.get('/', **host).status_code, 301)
        self.assertEqual(self.client.get('/', HTTP_X_FORWARDED_PROTO='https', **host).status_code, 200)
