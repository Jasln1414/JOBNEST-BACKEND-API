from django.db.models.signals import post_save
from django.dispatch import receiver
from user_account.models import User
from .models import ApplicationUpdate, Jobs, ApplyedJobs, Approvals
from .search import rebuild


@receiver(post_save, sender=User)
def search_new_company_name(sender, instance, created, update_fields, **kwargs):
    if not created and instance.user_type == 'employer' and (update_fields is None or 'full_name' in update_fields):
        rebuild(Jobs.objects.filter(employer__user=instance))


@receiver(post_save, sender=ApplyedJobs)
def create_or_get_approval(sender, instance, created, **kwargs):
    if created:
        employer = instance.job.employer  
        Approvals.objects.get_or_create(
            candidate=instance.candidate,
            employer=employer,
            defaults={'message': ''} 
        )


@receiver(post_save, sender=ApplyedJobs)
def record_status(sender, instance, created, **kwargs):
    last = None if created else instance.updates.last()
    if last is None and not created:  # applied before the history existed
        last = ApplicationUpdate.objects.create(
            application=instance, status='Application Send', created_at=instance.applyed_on)
    if last is None or last.status != instance.status:
        ApplicationUpdate.objects.create(application=instance, status=instance.status)
