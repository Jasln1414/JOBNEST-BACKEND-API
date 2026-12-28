"""Module containing serializers for the job application and user management API.

This module provides serializers for handling data serialization and
deserialization for models related to jobs, employers, candidates, and
applications using Django REST Framework.
"""

from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.utils import timezone
import logging
import os

from Empjob.models import Jobs, Question, Answer, ApplicationUpdate, ApplyedJobs, SavedJobs, Approvals
from Empjob import places
from Empjob.search import FIELDS as SEARCH_FIELDS
from user_account.files import ResumeLinkMixin
from user_account.models import Employer, Candidate, Education

# Configure logging
logger = logging.getLogger(__name__)

User = get_user_model()


def calculate_distance_km(lat1, lon1, lat2, lon2):
    """Calculate distance in kilometers using the Haversine formula."""
    import math
    try:
        if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
            return None
        lat1, lon1, lat2, lon2 = float(lat1), float(lon1), float(lat2), float(lon2)
        radius = 6371.0  # Earth's radius in km
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (
            math.sin(dlat / 2.0) ** 2
            + math.cos(math.radians(lat1))
            * math.cos(math.radians(lat2))
            * math.sin(dlon / 2.0) ** 2
        )
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
        return round(radius * c, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None



class QuestionSerializer(serializers.ModelSerializer):
    """Serializer for Question model.

    Serializes question data including ID, text, and question type.
    """

    class Meta:
        model = Question
        fields = ['id', 'text', 'question_type', 'options', 'help_text', 'required']
        extra_kwargs = {'options': {'allow_null': True}}

    def validate(self, data):
        data['text'] = data['text'].strip()
        if data.get('question_type') not in ('SINGLE', 'MULTIPLE'):
            data['options'] = []
            return data
        given = data.get('options')
        options = [' '.join(str(option).split()) for option in given] if isinstance(given, list) else []
        options = list(dict.fromkeys(option for option in options if option))
        if not 2 <= len(options) <= 10 or any(len(option) > 200 for option in options):
            raise serializers.ValidationError(f'Give 2 to 10 different options for: {data["text"]}')
        data['options'] = options
        return data


class ApplicationUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ApplicationUpdate
        fields = ['status', 'created_at']


def application_history(application):
    updates = ApplicationUpdateSerializer(application.updates.all(), many=True).data
    # Applications from before the history existed only know their first day.
    return updates or [{'status': 'Application Send', 'created_at': application.applyed_on}]


class PostJobSerializer(serializers.ModelSerializer):
    """Serializer for creating job postings with associated questions.

    Allows creation of a job with optional questions, linked to an employer.
    """

    questions = QuestionSerializer(many=True, required=False)

    class Meta:
        model = Jobs
        exclude = SEARCH_FIELDS
        depth = 1

    def create(self, validated_data):
        """Create a new job and its associated questions.

        Args:
            validated_data (dict): Validated data for job creation.

        Returns:
            Jobs: Created job instance.
        """
        questions_data = validated_data.pop('questions', [])
        employer = self.context['employer']
        if not validated_data.get('company_type'):
            validated_data['company_type'] = employer.company_type or None
        job = Jobs.objects.create(employer=employer, **validated_data)

        for question_data in questions_data:
            Question.objects.create(job=job, **question_data)

        return job

    def update(self, job, validated_data):
        """A job that moves to another place loses its old map position; saving finds the new one."""
        if validated_data.get('location', job.location) != job.location:
            validated_data = {**dict.fromkeys(places.FIELDS), **validated_data}
        return super().update(job, validated_data)


class EmployerSerializer(serializers.ModelSerializer):
    """Serializer for Employer model.

    Includes user details and profile picture URL, with read-only fields.
    """

    user_full_name = serializers.CharField(source='user.full_name', read_only=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    user_id = serializers.IntegerField(source='user.id', read_only=True)
    profile_pic = serializers.SerializerMethodField()

    class Meta:
        model = Employer
        fields = [
            'profile_pic', 'user_id', 'user_email', 'phone', 'id', 'industry',
            'user_full_name', 'headquarters', 'address', 'about', 'website_link',
            'company_type', 'latitude', 'longitude'
        ]

    def get_profile_pic(self, obj):
        """Get the absolute URL of the employer's profile picture.

        Args:
            obj (Employer): Employer instance.

        Returns:
            str: Absolute URL of the profile picture or None if not available.
        """
        if obj.profile_pic:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.profile_pic.url)
            return f"{self.context.get('MEDIA_URL', '')}{obj.profile_pic.url}"
        return None


class PublicEmployerSerializer(EmployerSerializer):
    """For pages that need no login: the company, without its email, phone or street address."""

    class Meta(EmployerSerializer.Meta):
        fields = [name for name in EmployerSerializer.Meta.fields
                  if name not in ('user_email', 'phone', 'address', 'latitude', 'longitude')]


class JobSerializer(serializers.ModelSerializer):
    """Serializer for Jobs model.

    Includes employer details, questions, application count, and edit permission.
    """

    employer = EmployerSerializer()
    questions = serializers.SerializerMethodField()
    applications_count = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    is_closed = serializers.SerializerMethodField()
    is_product_based = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()

    class Meta:
        model = Jobs
        exclude = SEARCH_FIELDS

    def get_is_closed(self, obj):
        return obj.is_closed

    def get_is_product_based(self, obj):
        return obj.is_product_based

    def get_distance_km(self, obj):
        if hasattr(obj, 'distance_km') and obj.distance_km is not None:
            return round(obj.distance_km, 2)
        request = self.context.get('request')
        if request and obj.latitude is not None and obj.longitude is not None:
            user_lat = request.query_params.get('lat')
            user_lng = request.query_params.get('lng')
            if user_lat and user_lng:
                return calculate_distance_km(user_lat, user_lng, obj.latitude, obj.longitude)
        return None

    def get_questions(self, obj):
        """Get serialized questions associated with the job.

        Args:
            obj (Jobs): Job instance.

        Returns:
            list: Serialized question data.
        """
        questions = obj.questions.all()
        return QuestionSerializer(questions, many=True).data

    def get_applications_count(self, obj):
        """Get the number of applications for the job.

        Args:
            obj (Jobs): Job instance.

        Returns:
            int: Count of applications.
        """
        return len(obj.applyedjobs_set.all())  # uses the prefetched rows

    def get_can_edit(self, obj):
        """Determine if the current user can edit the job.

        Args:
            obj (Jobs): Job instance.

        Returns:
            bool: True if the user can edit, False otherwise.
        """
        request = self.context.get('request')
        if request:
            return obj.employer.user == request.user or request.user.is_staff
        return False


class EducationSerializer(serializers.ModelSerializer):
    """Serializer for Education model.

    Serializes all fields of the education record.
    """

    class Meta:
        model = Education
        fields = '__all__'


class CandidateSerializer(ResumeLinkMixin, serializers.ModelSerializer):
    """Serializer for Candidate model.

    Includes education details and user information.
    """

    education = serializers.SerializerMethodField()
    user_name = serializers.CharField(source='user.full_name', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)

    class Meta:
        model = Candidate
        fields = '__all__'

    def get_education(self, obj):
        """Get serialized education records for the candidate.

        Args:
            obj (Candidate): Candidate instance.

        Returns:
            list: Serialized education data.
        """
        educations = obj.user.education.all()
        return EducationSerializer(educations, many=True).data


class AnswerSerializer(serializers.ModelSerializer):
    """Serializer for Answer model.

    Includes question text as a read-only field.
    """

    question_text = serializers.CharField(source='question.text', read_only=True)
    question_type = serializers.CharField(source='question.question_type', read_only=True)
    options = serializers.JSONField(source='question.choices', read_only=True)

    class Meta:
        model = Answer
        fields = ['id', 'candidate', 'question', 'question_text', 'question_type', 'options', 'answer_text']


class ApplyedForJobsSerializer(serializers.ModelSerializer):
    """Serializer for ApplyedJobs model.

    Includes candidate details and their answers.
    """

    candidate = CandidateSerializer()
    answers = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()

    def get_history(self, obj):
        return application_history(obj)

    class Meta:
        model = ApplyedJobs
        fields = '__all__'

    def get_answers(self, obj):
        """Get serialized answers for the applied job.

        Args:
            obj (ApplyedJobs): Applied job instance.

        Returns:
            list: Serialized answer data.
        """
        answers = [answer for question in obj.job.questions.all() for answer in question.answers.all()
                   if answer.candidate_id == obj.candidate_id]
        return AnswerSerializer(answers, many=True, context=self.context).data


class ApplicationSerializer(serializers.ModelSerializer):
    """Serializer for Jobs model with application details.

    Includes employer name, ID, applications, and questions.
    """

    employer_name = serializers.SerializerMethodField()
    employer_id = serializers.SerializerMethodField()
    applications = serializers.SerializerMethodField()
    questions = serializers.SerializerMethodField()

    class Meta:
        model = Jobs
        exclude = SEARCH_FIELDS

    def get_employer_name(self, obj):
        """Get the employer's full name.

        Args:
            obj (Jobs): Job instance.

        Returns:
            str: Employer's full name.
        """
        return obj.employer.user.full_name

    def get_employer_id(self, obj):
        """Get the employer's ID.

        Args:
            obj (Jobs): Job instance.

        Returns:
            int: Employer's ID.
        """
        return obj.employer.id

    def get_applications(self, obj):
        """Get serialized applications for the job.

        Args:
            obj (Jobs): Job instance.

        Returns:
            list: Serialized application data.
        """
        applications = obj.applyedjobs_set.all()
        serializer = ApplyedForJobsSerializer(applications, many=True)
        return serializer.data

    def get_questions(self, obj):
        """Get serialized questions for the job.

        Args:
            obj (Jobs): Job instance.

        Returns:
            list: Serialized question data.
        """
        questions = obj.questions.all()
        return QuestionSerializer(questions, many=True).data


class SavedJobSerializer(serializers.ModelSerializer):
    """Serializer for SavedJobs model.

    Includes job details.
    """

    job = JobSerializer()

    class Meta:
        model = SavedJobs
        fields = '__all__'


class ApprovalSerializer(serializers.ModelSerializer):
    """Serializer for Approvals model.

    Serializes basic approval fields.
    """

    class Meta:
        model = Approvals
        fields = ['id', 'candidate', 'employer', 'job', 'is_approved',
                  'is_rejected']


class ApplyedJobSerializer(serializers.ModelSerializer):
    """Serializer for ApplyedJobs model with job and candidate details.

    Includes job details and candidate name.
    """

    job = JobSerializer()
    candidate_name = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()
    answers = serializers.SerializerMethodField()

    class Meta:
        model = ApplyedJobs
        fields = ['id', 'job', 'status', 'candidate', 'applyed_on',
                  'candidate_name', 'history', 'answers']

    def get_history(self, obj):
        return application_history(obj)

    def get_answers(self, obj):
        answers = [answer for question in obj.job.questions.all() for answer in question.answers.all()
                   if answer.candidate_id == obj.candidate_id]
        return AnswerSerializer(answers, many=True).data

    def get_candidate_name(self, obj):
        """Get the candidate's full name.

        Args:
            obj (ApplyedJobs): Applied job instance.

        Returns:
            str: Candidate's full name.
        """
        return obj.candidate.user.full_name


class ApprovalsSerializer(serializers.ModelSerializer):
    """Serializer for Approvals model with nested candidate and employer data."""

    candidate = CandidateSerializer()
    employer = EmployerSerializer()

    class Meta:
        model = Approvals
        fields = ['id', 'candidate', 'employer', 'message', 'is_requested',
                  'is_approved', 'is_rejected', 'requested_at']


class JobSuggestionSerializer(serializers.ModelSerializer):
    """Serializer for Jobs model with suggestion fields."""

    class Meta:
        model = Jobs
        fields = ['title', 'location', 'jobtype', 'jobmode', 'industry',
                  'profile_pic']


class SearchSerializer(serializers.ModelSerializer):
    """Serializer for Jobs model with employer and profile picture details.

    Includes employer name and profile picture URL with fallback logic.
    """

    employer = PublicEmployerSerializer(read_only=True)
    employer_name = serializers.SerializerMethodField()
    profile_pic = serializers.SerializerMethodField()
    is_product_based = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()
    is_closed = serializers.SerializerMethodField()

    class Meta:
        model = Jobs
        fields = [
            'id', 'title', 'location', 'lpa', 'jobtype', 'jobmode', 'experience',
            'applyBefore', 'posteDate', 'about', 'responsibility', 'active',
            'industry', 'company_type', 'is_product_based', 'latitude', 'longitude',
            'city', 'state', 'country', 'distance_km', 'is_closed',
            'employer', 'employer_name', 'profile_pic',
        ]

    def get_is_closed(self, obj):
        return obj.is_closed

    def get_is_product_based(self, obj):
        return obj.is_product_based

    def get_distance_km(self, obj):
        if hasattr(obj, 'distance_km') and obj.distance_km is not None:
            return round(obj.distance_km, 2)
        request = self.context.get('request')
        if request and obj.latitude is not None and obj.longitude is not None:
            user_lat = request.query_params.get('lat')
            user_lng = request.query_params.get('lng')
            if user_lat and user_lng:
                return calculate_distance_km(user_lat, user_lng, obj.latitude, obj.longitude)
        return None


    def get_employer_name(self, obj):
        """Get the employer's full name with fallback.

        Args:
            obj (Jobs): Job instance.

        Returns:
            str: Employer's full name or "Unnamed Employer" if unavailable.
        """
        try:
            return (obj.employer.user.full_name if obj.employer and
                    obj.employer.user else "Unnamed Employer")
        except Exception as e:
            logger.error(f"Error getting employer_name for job {obj.id}: {str(e)}")
            return "Unnamed Employer"

    def get_profile_pic(self, obj):
        """Get the absolute URL of the employer's profile picture.

        Args:
            obj (Jobs): Job instance.

        Returns:
            str: Absolute URL of the profile picture or default URL if unavailable.
        """
        default_url = "/media/company_pic/default.png"  
        try:
            if not obj.employer:
                logger.warning(f"No employer for job {obj.id}: {obj.title}")
                return default_url
            if obj.employer.profile_pic:
                request = self.context.get('request')
                if request:
                    return request.build_absolute_uri(obj.employer.profile_pic.url)
                return f"{self.context.get('MEDIA_URL', '')}{obj.employer.profile_pic.url}"
            logger.info(f"No profile_pic for job {obj.title}")
            return default_url
        except Exception as e:
            logger.error(f"Error building profile_pic for job {obj.title}: {str(e)}")
            return default_url