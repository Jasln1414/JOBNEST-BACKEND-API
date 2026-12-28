from celery import shared_task

from . import billing


@shared_task
def expire_pro():
    return f'{billing.expire()} candidate plans ended.'
