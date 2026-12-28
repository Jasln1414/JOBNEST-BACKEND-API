from decimal import Decimal, InvalidOperation

from django.contrib.postgres.indexes import GinIndex
from django.db import models
from user_account.models import Employer,Candidate
from django.utils import timezone

from . import places, search
# Create your models here.

class Jobs(models.Model):
    COMPANY_TYPE_CHOICES = Employer.COMPANY_TYPES

    title = models.CharField(max_length=60, blank=True, null=True)
    location = models.CharField(max_length=100, blank=True, null=True)
    latitude = models.FloatField(blank=True, null=True)
    longitude = models.FloatField(blank=True, null=True)
    city = models.CharField(max_length=100, blank=True, null=True, db_index=True)
    state = models.CharField(max_length=100, blank=True, null=True)
    country = models.CharField(max_length=100, blank=True, null=True, default="India")
    company_type = models.CharField(
        max_length=50,
        choices=COMPANY_TYPE_CHOICES,
        blank=True,
        null=True
    )
    lpa = models.CharField(max_length=20, blank=True, null=True)
    jobtype = models.CharField(max_length=30, blank=True, null=True)
    jobmode = models.CharField(max_length=30, blank=True, null=True)
    experience = models.CharField(max_length=50)
    applyBefore = models.DateField(blank=True, null=True)
    posteDate = models.DateTimeField(auto_now_add=True)  
    about = models.TextField(blank=True, null=True)
    responsibility = models.TextField(blank=True, null=True)
    active = models.BooleanField(default=True)
    industry = models.CharField(blank=True, null=True)
    employer = models.ForeignKey(Employer, on_delete=models.CASCADE, related_name="employer_jobs")
    # The words of the job for the search, see search.py
    search_title = models.TextField(blank=True, default='', editable=False)
    search_place = models.TextField(blank=True, default='', editable=False)
    search_text = models.TextField(blank=True, default='', editable=False)

    def save(self, *args, update_fields=None, **kwargs):
        # Closing a job, for example, does not change its words.
        if update_fields is None or not {'active', 'latitude', 'longitude'}.issuperset(update_fields):
            places.fill(self)
            search.fill(self)
            if update_fields is not None:
                update_fields = {*update_fields, *places.FIELDS, *search.FIELDS}
        super().save(*args, update_fields=update_fields, **kwargs)

    @property
    def is_product_based(self):
        """Check if job belongs to a product-based company."""
        return (self.company_type or '').strip().lower() == 'product-based'


    def __str__(self):
        return self.title or f"Job {self.id}"

    class Meta:
        indexes = [
            models.Index(fields=['employer', 'title']),
            models.Index(fields=['active', '-posteDate', '-id'], name='jobs_open_newest'),
            models.Index(fields=['company_type', 'active', '-posteDate'], name='jobs_type_newest'),
            models.Index(fields=['employer', '-active', '-posteDate'], name='jobs_of_employer'),
            models.Index(fields=['active', 'applyBefore'], name='jobs_open_until'),
            models.Index(fields=['latitude', 'longitude'], name='jobs_place'),
            GinIndex(fields=['search_text'], name='jobs_search_text', opclasses=['gin_trgm_ops']),
            GinIndex(fields=['search_place'], name='jobs_search_place', opclasses=['gin_trgm_ops']),
        ]

    @property
    def is_closed(self):
        """Check if job is expired and deactivate automatically."""
        if self.applyBefore and self.applyBefore < timezone.localdate():
            if self.active:  
                self.active = False
                self.save(update_fields=['active'])
            return True
        return False




class SavedJobs(models.Model):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE)
    job = models.ForeignKey(Jobs, on_delete=models.CASCADE)

    class Meta:
        unique_together = ('candidate', 'job')  

    def __str__(self):
        return f"{self.candidate} saved {self.job}"



    

class ApplyedJobs(models.Model):
    STATUS_CHOICES = (
        ("Application Send", "Application Send"),
        ("Application Viewed", "Application Viewed"),
        ("Resume Viewed", "Resume Viewed"),
        ("Pending", "Pending"),
        ("ShortListed", "ShortListed"),
        ("Interview Scheduled", "Interview Scheduled"),
        ("Accepted", "Accepted"),
        ("Rejected", "Rejected"),
        ("Interview Cancelled", "Interview Cancelled"),
    )
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE)
    job = models.ForeignKey(Jobs, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="Application Send")
    applyed_on = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('candidate', 'job')  
        indexes = [
            models.Index(fields=['candidate', '-applyed_on', '-id'], name='applications_newest'),
        ]

    def __str__(self):
        return f"{self.candidate} - {self.job}"


    
class Approvals(models.Model):
    candidate= models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="approvals")
    employer= models.ForeignKey(Employer, on_delete=models.CASCADE, related_name="approvals")
    message = models.TextField(blank=True, null=True)
    is_approved= models.BooleanField(default=False)
    is_requested = models.BooleanField(default=False)
    is_rejected= models.BooleanField(default=False)
    requested_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ('candidate', 'employer')  

    def __str__(self):
        return f"{self.candidate.user.full_name} - {self.employer.user.full_name} - {self.is_approved}"


class ApplicationUpdate(models.Model):
    """One line of an application's history. signals.py adds it whenever the status changes."""
    application = models.ForeignKey(ApplyedJobs, on_delete=models.CASCADE, related_name='updates')
    status = models.CharField(max_length=20)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [models.Index(fields=['application', 'created_at', 'id'], name='updates_in_order')]

    def __str__(self):
        return f"{self.application}: {self.status}"


class Question(models.Model):
    TYPES = (
        ('TEXT', 'Written answer'),
        ('SINGLE', 'Choose one'),
        ('MULTIPLE', 'Choose several'),
        ('YES_NO', 'Yes or no'),
        ('NUMBER', 'Number'),
    )
    job = models.ForeignKey(Jobs, on_delete=models.CASCADE, related_name='questions')
    text = models.TextField()  
    question_type = models.CharField(max_length=10, choices=TYPES, default='TEXT')
    options = models.JSONField(default=list, blank=True)  # for SINGLE and MULTIPLE
    help_text = models.CharField(max_length=200, blank=True, default='')
    required = models.BooleanField(default=True)

    @property
    def choices(self):
        return ['Yes', 'No'] if self.question_type == 'YES_NO' else self.options

    def check_answer(self, given):
        """The answer as stored, one choice per line. Raises ValueError with a message for the candidate."""
        parts = given if isinstance(given, list) else [given]
        parts = [str(part).strip() for part in parts if part is not None and str(part).strip()]
        if not parts:
            if self.required:
                raise ValueError('Please answer all the questions.')
            return ''
        if self.question_type in ('SINGLE', 'MULTIPLE', 'YES_NO'):
            if any(part not in self.choices for part in parts) or (len(parts) > 1 and self.question_type != 'MULTIPLE'):
                raise ValueError(f'Please choose from the options for: {self.text}')
            return '\n'.join(choice for choice in self.choices if choice in parts)
        answer = parts[0]
        if self.question_type == 'NUMBER':
            try:
                valid = Decimal(answer).is_finite()
            except InvalidOperation:
                valid = False
            if not valid:
                raise ValueError(f'Please enter a number for: {self.text}')
        if len(answer) > 5000:
            raise ValueError(f'Please shorten your answer to: {self.text}')
        return answer

    def __str__(self):
        return self.text[:50]


class Answer(models.Model):
    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='answers')
    answer_text = models.TextField()
    question_text = models.TextField(null=True, blank=True)
