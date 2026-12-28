"""Settings for the automated tests: no Postgres, Redis, SMTP or real keys needed.

Run with: python manage.py test tests --settings=backend.test_settings
"""
import os

for _name in (
    'SECRET_KEY', 'DB_NAME', 'DB_USER', 'DB_PASSWORD',
    'EMAIL_HOST_USER', 'EMAIL_HOST_PASSWORD', 'DEFAULT_FROM_EMAIL',
    'CLOUDINARY_CLOUD_NAME', 'CLOUDINARY_API_KEY', 'CLOUDINARY_API_SECRET',
):
    # Assigned, not defaulted, so real values never reach a test run.
    os.environ[_name] = 'test-only-value-that-is-long-enough-for-hs256'

from .settings import *  # noqa: E402,F401,F403

# Real keys in .env must never be used by a test run.
STRIPE_SECRET_KEY = STRIPE_PUBLISHABLE_KEY = STRIPE_PRO_PRICE_ID = STRIPE_WEBHOOK_SECRET = ANTHROPIC_API_KEY = BREVO_API_KEY = ''

ZEGO_APP_ID = 1234567890
ZEGO_SERVER_SECRET = 'test-only-secret-of-32-characters'[:32]

DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
SESSION_ENGINE = 'django.contrib.sessions.backends.db'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
CELERY_TASK_ALWAYS_EAGER = True

# Jobs.industry has no max_length, which Postgres allows and SQLite does not.
from django.db.backends.sqlite3.base import DatabaseWrapper  # noqa: E402

SILENCED_SYSTEM_CHECKS = ['fields.E120']
DatabaseWrapper.data_types = {**DatabaseWrapper.data_types, 'CharField': 'text'}

# Django emails admins about 5xx responses; tests that expect one don't need it.
LOGGING = {'version': 1, 'disable_existing_loggers': False,
           'loggers': {'django': {'handlers': [], 'level': 'INFO'}}}
