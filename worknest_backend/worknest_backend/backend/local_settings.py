"""Settings for running WorkNest on one computer, without Docker or Redis.

Uses the PostgreSQL named in .env. Everything else that normally lives in Redis is
kept in memory, so run only one server process and never use this file on a real server.

    python manage.py runserver 127.0.0.1:8765 --settings=backend.local_settings
"""
import sys

from .settings import *  # noqa: F401,F403
from .settings import BASE_DIR, DATABASES, EMAIL_HOST_USER

DEBUG = True
ALLOWED_HOSTS = ['localhost', '127.0.0.1']
if 'runserver' in sys.argv:  # faster, see settings.py
    DATABASES['default'].update(
        OPTIONS={'pool': {'min_size': 2, 'max_size': 10, 'timeout': 10}}, CONN_HEALTH_CHECKS=True)

CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
SESSION_ENGINE = 'django.contrib.sessions.backends.db'

# Background tasks run at once instead of waiting for a worker.
CELERY_TASK_ALWAYS_EAGER = True

# Without an email account in .env, emails are saved as files in local_mails.
if not EMAIL_HOST_USER:
    EMAIL_HOST_USER = DEFAULT_FROM_EMAIL = 'worknest@localhost'
    EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
    EMAIL_FILE_PATH = f'{BASE_DIR}/local_mails'
    SHOW_CODES_ON_PAGE = True
