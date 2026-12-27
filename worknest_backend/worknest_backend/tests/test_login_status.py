from datetime import timedelta

from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from .base import PortalData


class LoginStatusTests(PortalData, TestCase):
    """The frontend renews the login on 401, so 403 must mean "not allowed"."""

    url = '/api/account/user/details'

    def test_missing_login_is_401(self):
        self.assertEqual(self.api().get(self.url).status_code, 401)

    def test_expired_login_is_401(self):
        token = AccessToken.for_user(self.cand_user)
        token.set_exp(lifetime=-timedelta(minutes=1))
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(client.get(self.url).status_code, 401)

    def test_wrong_role_is_403(self):
        self.assertEqual(self.api(self.cand_user).get('/dashboard/clist/').status_code, 403)
