"""Extras for candidates: resume checks, and the Pro plan that allows more of them."""
from datetime import timedelta

from django.db import models
from django.utils import timezone

from Empjob.models import Jobs
from user_account.models import Candidate


class CandidateSubscription(models.Model):
    """A copy of what Stripe says, or a month of Pro given by an admin (then Stripe knows nothing about it)."""
    ACTIVE = ('active', 'trialing')
    GIVEN, EXPIRED = 'given', 'expired'
    NOT_AT_STRIPE = 'given_'  # stands in for the Stripe customer of someone who never paid
    RENEWAL_TIME = timedelta(days=2)  # how late the news of a renewal may arrive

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
        """The end date decides too, so Pro ends on time even when nobody tells us."""
        if self.on_hold:
            return False
        if self.status == self.GIVEN:
            return self.current_period_end > timezone.now()
        return self.status in self.ACTIVE and (
            not self.current_period_end or self.current_period_end + self.RENEWAL_TIME > timezone.now())

    @property
    def is_overdue(self):
        """The paid month is over and Stripe has not told us what happened next."""
        return self.status in self.ACTIVE and bool(self.current_period_end) and self.current_period_end <= timezone.now()

    @property
    def is_at_stripe(self):
        return not self.stripe_customer_id.startswith(self.NOT_AT_STRIPE)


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
