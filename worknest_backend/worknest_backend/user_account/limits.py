"""Slow down password guessing and mail flooding. Counters live in the cache (Redis)."""
import hashlib
import logging

from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.throttling import BaseThrottle

from django.core.cache import cache
from .otp import _count

logger = logging.getLogger(__name__)

WINDOW = 15 * 60
TRIES_PER_ACCOUNT = 5      # one address, one account: others cannot lock the owner out
FAILURES_PER_ADDRESS = 100  # one address, any account; offices share an address
MAILS_PER_ADDRESS = 30     # sign-up and code requests per hour


class TooManyAttempts(APIException):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS

    def __init__(self, text):
        # The pages read "message" or "error", depending on the form.
        super().__init__({'message': text, 'error': text})


def _address(request):
    if settings.CLIENT_IP_HEADER:
        address = request.META.get('HTTP_' + settings.CLIENT_IP_HEADER.upper().replace('-', '_'))
        if address:
            return address
    return BaseThrottle().get_ident(request)  # respects REST_FRAMEWORK['NUM_PROXIES']


def _keys(request, email):
    address = _address(request)
    account = hashlib.sha256(f'{address}|{str(email).strip().lower()}'.encode()).hexdigest()
    return f'login:account:{account}', f'login:address:{address}'


def _safely(action, fallback):
    """A cache outage must not lock everyone out."""
    try:
        return action()
    except Exception:
        logger.exception('Attempt limits are off: the cache is not available')
        return fallback


def start_login(request, email):
    """Counts the try before the password is checked, so parallel guesses count too."""
    account, address = _keys(request, email)
    if (_safely(lambda: _count(account, WINDOW), 0) > TRIES_PER_ACCOUNT
            or _safely(lambda: cache.get(address, 0), 0) >= FAILURES_PER_ADDRESS):
        raise TooManyAttempts('Too many failed attempts. Please wait 15 minutes and try again.')


def finish_login(request, email, success):
    account, address = _keys(request, email)
    if success:
        _safely(lambda: cache.delete(account), None)
    else:
        _safely(lambda: _count(address, WINDOW), None)


class LoginLimit:
    """Mixin for API views that check a password."""
    login_email = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method == 'POST':
            email = request.data.get('email') if hasattr(request.data, 'get') else ''
            start_login(request, email)
            self.login_email = str(email)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if self.login_email is not None:
            data = response.data if isinstance(response.data, dict) else {}
            finish_login(request, self.login_email, 'access' in data or 'access_token' in data)
        return response


class MailLimit:
    """Mixin for API views that send an email to anyone who asks."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method == 'POST':
            key = f'mail:address:{_address(request)}'
            if _safely(lambda: _count(key, 60 * 60), 0) > MAILS_PER_ADDRESS:
                raise TooManyAttempts('Too many requests. Please try again in an hour.')


def admin_site_login(request):
    """The login page of /admin/, with the same limit."""
    if request.method != 'POST':
        return admin.site.login(request)
    email = request.POST.get('username', '')
    try:
        start_login(request, email)
    except TooManyAttempts as error:
        return HttpResponse(error.detail['message'], status=error.status_code, content_type='text/plain')
    response = admin.site.login(request)
    finish_login(request, email, response.status_code == 302)
    return response
