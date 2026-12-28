"""Extras for candidates: resume checks, and the plans that allow more of them."""
from datetime import timedelta

from django.db import models
from django.utils import timezone

from Empjob.models import Jobs
from user_account.models import Candidate


class CandidatePlan(models.Model):
    """A plan that candidates can buy for one month. The admin adds and changes them."""
    name = models.CharField(max_length=40, unique=True)
    description = models.CharField(max_length=200)
    price = models.FloatField(help_text='For one month, in rupees')
    price_usd = models.FloatField(null=True, blank=True, help_text='The same in US dollars. Empty: only sold in rupees')
    checks = models.PositiveIntegerField(help_text='Resume checks a month')
    on_sale = models.BooleanField(default=True, help_text='Off: nobody can buy it, but those who have it keep it')

    class Meta:
        ordering = ['price', 'id']

    def __str__(self):
        return self.name


class CandidateSubscription(models.Model):
    """The last month of a plan: paid once at Stripe, or given by an admin (then Stripe knows nothing about it).

    ACTIVE is only for the older plans that Stripe charged every month."""
    ACTIVE = ('active', 'trialing')
    PAID, GIVEN, EXPIRED = 'paid', 'given', 'expired'
    ONE_MONTH = (PAID, GIVEN)  # end by themselves
    NOT_AT_STRIPE = 'given_'  # stands in for the Stripe customer of someone who never paid
    RENEWAL_TIME = timedelta(days=2)  # how late the news of a renewal may arrive

    candidate = models.OneToOneField(Candidate, on_delete=models.CASCADE, related_name='subscription')
    # Protected: deleting a plan must not take it away from those who have it.
    plan = models.ForeignKey(CandidatePlan, on_delete=models.PROTECT, null=True, related_name='subscriptions')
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
        """Has a plan now, whichever it is. The end date decides too, so it ends on time even when nobody tells us."""
        if self.on_hold:
            return False
        if self.status in self.ONE_MONTH:
            return self.current_period_end > timezone.now()
        return self.status in self.ACTIVE and (
            not self.current_period_end or self.current_period_end + self.RENEWAL_TIME > timezone.now())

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
