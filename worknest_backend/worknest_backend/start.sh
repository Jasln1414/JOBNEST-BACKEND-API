#!/bin/bash
# Starts everything the backend needs on a hosting service: the web server and the worker,
# which sends emails and (-B) ends plans and jobs that are over, every hour.
set -e
cd "$(dirname "$0")"

python manage.py migrate --noinput
python manage.py collectstatic --noinput

trap 'kill $(jobs -p) 2>/dev/null; wait; exit 0' TERM INT
celery -A backend.celery_app worker -B --pool=solo --loglevel=info &
DB_POOL=True daphne -b 0.0.0.0 -p "${PORT:-8000}" backend.asgi:application &

# If one of them stops, stop the container, so the hosting service starts it again.
wait -n || true
echo "The web server or the email worker stopped"
kill $(jobs -p) 2>/dev/null || true
exit 1
