from celery import shared_task  # type: ignore
from django.utils import timezone

from .models import EmployerSubscription


@shared_task
def expire_subscriptions():
    """Only tidies the status; every check also looks at the end date."""
    count = EmployerSubscription.objects.filter(
        status='active', end_date__lte=timezone.now()).update(status='inactive')
    return f"{count} subscriptions expired."
