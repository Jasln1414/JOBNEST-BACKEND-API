"""One-time codes and password-reset tokens, kept in the cache (Redis).

Only keyed hashes are stored. Codes expire, allow a few attempts, work once,
and a user can only be sent a limited number per hour.
"""
import secrets

from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import constant_time_compare, salted_hmac

TTL = 10 * 60
MAX_ATTEMPTS = 5
MAX_SENDS_PER_HOUR = 5


def _digest(value):
    return salted_hmac('user_account.otp', value, algorithm='sha256').hexdigest()


def _count(key, ttl):
    """Atomically count one event and return the total within the window."""
    cache.add(key, 0, ttl)
    try:
        return cache.incr(key)
    except ValueError:  # the window ended between the two calls
        cache.set(key, 1, ttl)
        return 1


def may_send(user):
    return _count(f'otp:sends:{user.pk}', 60 * 60) <= MAX_SENDS_PER_HOUR


def new_code():
    return f'{secrets.randbelow(10 ** 6):06d}'


def store_code(user, code):
    cache.set(f'otp:code:{user.pk}', _digest(f'{user.pk}:{code}'), TTL)
    cache.delete(f'otp:attempts:{user.pk}')
    if settings.SHOW_CODES_ON_PAGE:
        cache.set(f'otp:page:{user.email}', code, TTL)


def code_for_page(request, email):
    """Extra response data for a computer without an email account: the code itself.

    Off by default, and never given to another computer.
    """
    if not settings.SHOW_CODES_ON_PAGE or request.META.get('REMOTE_ADDR') not in ('127.0.0.1', '::1'):
        return {}
    code = cache.get(f'otp:page:{email}')
    return {'local_code': code} if code else {}


def use_code(user, code):
    """Return True once for the right code; wrong guesses are counted."""
    key = f'otp:code:{user.pk}'
    stored = cache.get(key)
    if stored is None:
        return False
    if _count(f'otp:attempts:{user.pk}', TTL) > MAX_ATTEMPTS:
        cache.delete(key)
        return False
    if not constant_time_compare(stored, _digest(f'{user.pk}:{code}')):
        return False
    return bool(cache.delete(key))


def new_reset_token(user):
    token = secrets.token_urlsafe(32)
    cache.set(f'otp:reset:{_digest(token)}', user.pk, TTL)
    return token


def use_reset_token(user, token):
    """Return True once if the token was issued to this user."""
    if not isinstance(token, str) or not token:
        return False
    key = f'otp:reset:{_digest(token)}'
    return cache.get(key) == user.pk and bool(cache.delete(key))
