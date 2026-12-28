"""Extras for candidates: resume checks, and the Pro plan that allows more of them."""
from django.db import models

from Empjob.models import Jobs
from user_account.models import Candidate


class CandidateSubscription(models.Model):
    """A copy of what Stripe says. Stripe is always the one that decides."""
    ACTIVE = ('active', 'trialing')

    candidate = models.OneToOneField(Candidate, on_delete=models.CASCADE, related_name='subscription')
    stripe_customer_id = models.CharField(max_length=100, unique=True)
    stripe_subscription_id = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=30, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    on_hold = models.BooleanField(default=False, help_text='Set after a refund or a dispute. Pro is off until this is cleared.')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.candidate} ({self.status or "not started"})'

    @property
    def is_pro(self):
        return self.status in self.ACTIVE and not self.on_hold


class SkillCheck(models.Model):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name='skill_checks')
    job = models.ForeignKey(Jobs, on_delete=models.SET_NULL, null=True, blank=True)
    job_title = models.CharField(max_length=60, blank=True)
    used_ai = models.BooleanField(default=False)
    result = models.JSONField(null=True, blank=True)  # empty while the check is running
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['candidate', '-created_at'], name='checks_newest')]

    def __str__(self):
        return f'{self.candidate}: {self.job_title or "general"}'
