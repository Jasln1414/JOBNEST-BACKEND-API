from celery import shared_task  # type: ignore

from . import services


@shared_task
def expire_subscriptions():
    return f'{services.expire()} subscriptions expired.'
