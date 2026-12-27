from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import ApplicationUpdate, Jobs, ApplyedJobs, Approvals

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
