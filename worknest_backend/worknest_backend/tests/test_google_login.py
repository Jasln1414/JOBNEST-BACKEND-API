import time
from datetime import datetime, timedelta, timezone
from unittest import mock

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.test import TestCase

from user_account.models import Candidate, Employer
from .base import PortalData

VERIFY = 'user_account.api.views.id_token.verify_oauth2_token'


class GoogleLoginTests(PortalData, TestCase):
    def login(self, role, email):
        info = {'email': email, 'email_verified': True, 'name': 'New Person', 'picture': 'https://example.com/me.png'}
        with mock.patch(VERIFY, return_value=info) as verify:
            response = self.api().post(f'/api/account/auth/{role}/', {'client_id': 'x'}, format='json')
        self.audience = verify.call_args.args[2]
        return response

    def test_new_candidate_is_signed_in(self):
        with self.settings(GOOGLE_CLIENT_ID='our-id'):
            response = self.login('candidate', 'new@example.com')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['user_type'], 'candidate')
        self.assertEqual(self.audience, 'our-id')
        self.assertTrue(Candidate.objects.filter(user__email='new@example.com').exists())

    def test_new_employer_waits_for_approval(self):
        self.assertEqual(self.login('employer', 'boss@example.com').status_code, 403)
        employer = Employer.objects.get(user__email='boss@example.com')
        self.assertFalse(employer.profile_pic)
        employer.is_approved_by_admin = True
        employer.save()
        self.assertEqual(self.login('employer', 'boss@example.com').status_code, 200)

    def test_wrong_audience_is_rejected(self):
        with mock.patch(VERIFY, side_effect=ValueError('wrong audience')):
            for role in ('candidate', 'employer'):
                response = self.api().post(f'/api/account/auth/{role}/', {'client_id': 'x'}, format='json')
                self.assertEqual(response.status_code, 400)

    def test_a_slightly_slow_clock_is_accepted(self):
        """Google's token is made for real here; only its public key is ours."""
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test')])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                .sign(private, hashes.SHA256())).public_bytes(serialization.Encoding.PEM).decode()
        for seconds, expected in ((5, 200), (300, 400)):
            made = int(time.time()) + seconds
            token = jwt.encode({'iss': 'https://accounts.google.com', 'aud': 'our-id', 'email': 'slow@example.com', 'email_verified': True, 'name': 'Slow Clock',
                                'iat': made, 'exp': made + 3600}, private, algorithm='RS256', headers={'kid': 'k'})
            with self.settings(GOOGLE_CLIENT_ID='our-id'), mock.patch('google.oauth2.id_token._fetch_certs', return_value={'k': cert}):
                response = self.api().post('/api/account/auth/candidate/', {'client_id': token}, format='json')
            self.assertEqual(response.status_code, expected)
