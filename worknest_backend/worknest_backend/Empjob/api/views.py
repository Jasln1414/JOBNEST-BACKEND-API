
# Standard library imports
import logging
import math
from datetime import datetime, timedelta
from django.db import transaction
# Django imports
from django.conf import settings
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.db.models import Prefetch, Q

# Third-party imports
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.pagination import PageNumberPagination
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from user_account.access import ProfileCompleted

from django.db import transaction
from django.db import transaction

# Local app imports
from .serializer import (
    PostJobSerializer, EmployerSerializer, JobSerializer, CandidateSerializer,
    ApplyedJobSerializer, ApplicationSerializer, QuestionSerializer, SavedJobSerializer,
    ApprovalsSerializer, SearchSerializer, calculate_distance_km
)
from user_account.models import Employer, Candidate, User
from careers.resume import own_skills
from Empjob import places, search
from Empjob.models import Jobs, Question, Answer, ApplyedJobs, SavedJobs, Approvals
from payment.models import EmployerSubscription
from payment.services import expire, running_subscriptions
from chat.utils import notify_user, push
from Interview.api.views import queue_mail
from Interview.tasks import send_acceptance_mail

from django.db import transaction




logger = logging.getLogger(__name__)

@ensure_csrf_cookie
def get_csrf_token(request):
    """Set and return the CSRF token in a cookie.

    Args:
        request: HTTP request object.

    Returns:
        JsonResponse: Response containing the CSRF token.
    """
    return JsonResponse({'csrfToken': get_token(request)})




class PostJob(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        try:
           
            with transaction.atomic():
                user = request.user
                logger.info(f"Attempting job post by User {user.id}")
                
                if user.user_type != 'employer':
                    return Response(
                        {"error": "Only employers can post jobs"}, 
                        status=status.HTTP_403_FORBIDDEN
                    )
                
                try:
                    employer = Employer.objects.get(user=user)
                    logger.info(f"User {user.id} maps to Employer {employer.id}")
                except Employer.DoesNotExist:
                    logger.error(f"No employer profile for user {user.id}")
                    return Response(
                        {"error": "Employer profile not found"}, 
                        status=status.HTTP_404_NOT_FOUND
                    )

                if not employer.is_approved_by_admin:
                    return Response(
                        {"error": "Your account is waiting for admin approval."},
                        status=status.HTTP_403_FORBIDDEN
                    )

                active_subscription = (running_subscriptions()
                                       .select_for_update(of=('self',))
                                       .select_related('plan')
                                       .filter(employer=employer).first())
                
                if not active_subscription:
                    logger.warning(f"No active subscription for employer {employer.id}")
                    return Response(
                        {
                            "error": "No active subscription found",
                            "subscription_required": True,
                            "message": "Please subscribe to post jobs"
                        }, 
                        status=status.HTTP_402_PAYMENT_REQUIRED
                    )
                
                # Debug logging
                logger.info(
                    f"Subscription details - "
                    f"Limit: {active_subscription.job_limit}, "
                    f"Used: {active_subscription.subscribed_job}, "
                    f"Plan: {getattr(active_subscription.plan, 'name', None)}"
                )
                
                # Validation
                if active_subscription.job_limit <= 0:
                    logger.error(f"Invalid job limit configuration for employer {employer.id}")
                    return Response(
                        {
                            "error": "Your plan doesn't allow job postings",
                            "message": "Please upgrade your subscription"
                        }, 
                        status=status.HTTP_403_FORBIDDEN
                    )
                
                if (active_subscription.subscribed_job >= active_subscription.job_limit 
                    and active_subscription.job_limit != 9999):
                    logger.warning(
                        f"Job limit reached for employer {employer.id}: "
                        f"{active_subscription.subscribed_job}/{active_subscription.job_limit}"
                    )
                    return Response(
                        {
                            "error": "Job limit reached",
                            "message": "You've reached your plan's job posting limit."
                        }, 
                        status=status.HTTP_403_FORBIDDEN
                    )
                
                serializer = PostJobSerializer(data=request.data, context={'employer': employer})
                if serializer.is_valid():
                    job = serializer.save()
                    active_subscription.subscribed_job += 1
                    active_subscription.save()
                    return Response(
                        {"message": "Job posted successfully"}, 
                        status=status.HTTP_201_CREATED
                    )
                
                logger.error(f"Serializer errors: {serializer.errors}")
                return Response(
                    serializer.errors, 
                    status=status.HTTP_400_BAD_REQUEST
                )
                
        except Exception as e:
            logger.exception(f"Unexpected error in PostJob for user {user.id if 'user' in locals() else 'unknown'}")
           
            return Response(
                {"error": "An unexpected error occurred while processing your request"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )




class JobUsageView(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request):
        logger.info(f"JobUsageView endpoint hit! User ID: {request.user.id}")
        try:
            user = request.user
            if not hasattr(user, 'user_type') or user.user_type.lower() != 'employer':
                logger.error("User is not an employer")
                return Response({"error": "Only employers can access this information"}, status=status.HTTP_403_FORBIDDEN)

            employers = Employer.objects.filter(user=user)
            if not employers.exists():
                logger.error(f"No employer profiles found for user_id: {user.id}")
                return Response({"error": "Employer profile not found"}, status=status.HTTP_404_NOT_FOUND)

            employer_ids = [e.id for e in employers]

            expire(EmployerSubscription.objects.filter(employer__in=employers))  # also without the hourly task
            # Get active subscription
            subscription = running_subscriptions(
                ('active', 'restricted')).filter(employer__in=employers).first()

            # The last plan that ended, whatever its status says (never an unpaid order)
            renewal_subscription = EmployerSubscription.objects.filter(
                employer__in=employers
            ).exclude(status='pending').exclude(
                status__in=['active', 'restricted'], end_date__gt=timezone.now()
            ).order_by('-end_date').first()

            job_count = Jobs.objects.filter(employer__in=employers, active=True).count()

            if subscription:
                subscribed_job_count = subscription.subscribed_job
                job_limit = subscription.job_limit 
                remaining_jobs = "Unlimited" if job_limit == 9999 else max(0, job_limit - subscribed_job_count)
                usage_stats = {
                    "job_count": job_count,
                    "has_active_subscription": True,
                    "subscription_plan": subscription.plan.name,
                    "subscription_plan_id": subscription.plan_id,
                    "job_limit": job_limit,
                    "remaining_jobs": remaining_jobs,
                    "subscription_end_date": subscription.end_date.isoformat(),
                    "subscription_status": subscription.status,  # Include restricted status
                    "existing_subscription_id": subscription.reference,
                    "renewal_subscription_id": renewal_subscription.reference if renewal_subscription else None,
                    "renewal_subscription_plan": renewal_subscription.plan.name if renewal_subscription else None,
                    "renewal_subscription_end_date": renewal_subscription.end_date.isoformat() if renewal_subscription else None,
                }
            else:
                usage_stats = {
                    "job_count": job_count,
                    "has_active_subscription": False,
                    "subscription_plan": None,
                    "job_limit": 0,
                    "remaining_jobs": 0,
                    "subscription_end_date": None,
                    "subscription_status": None,
                    "existing_subscription_id": None,
                    "renewal_subscription_id": renewal_subscription.reference if renewal_subscription else None,
                    "renewal_subscription_plan": renewal_subscription.plan.name if renewal_subscription else None,
                    "renewal_subscription_end_date": renewal_subscription.end_date.isoformat() if renewal_subscription else None,
                }

            logger.info(f"Returning usage stats: {usage_stats}")
            return Response(usage_stats, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error in JobUsageView: {str(e)}")
            return Response({"error": "Something went wrong. Please try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class EditJob(APIView):
    """API view to edit an existing job posting."""

    permission_classes = [ProfileCompleted]

    def post(self, request):
        
        job_id = request.data.get("jobId")
        try:
            job = Jobs.objects.get(id=job_id, employer__user=request.user)
        except Jobs.DoesNotExist:
            return Response(
                {"message": "Job not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # The questions stay as they were: candidates have already answered them.
        changes = {name: value for name, value in request.data.items() if name != 'questions'}
        serializer = PostJobSerializer(instance=job, data=changes, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        field, problems = next(iter(serializer.errors.items()))
        return Response(
            {"message": f"{field}: {problems[0]}", "errors": serializer.errors},
            status=status.HTTP_400_BAD_REQUEST
        )


class ProfileView(APIView):
    """API view to retrieve the user's profile based on their type."""

    permission_classes = [ProfileCompleted]

    def get(self, request):

        user = request.user
        try:
            candidate = Candidate.objects.get(user=user)
            serializer = CandidateSerializer(candidate,
                                            context={'request': request})
            return Response({
                'user_type': 'candidate',
                'data': serializer.data
            }, status=status.HTTP_200_OK)
        except Candidate.DoesNotExist:
            try:
                employer = Employer.objects.get(user=user)
                serializer = EmployerSerializer(employer,
                                               context={'request': request})
                return Response({
                    'user_type': 'employer',
                    'data': serializer.data
                }, status=status.HTTP_200_OK)
            except Employer.DoesNotExist:
                return Response({
                    "message": "User profile not found",
                    "detail": ("No candidate or employer profile exists "
                               "for this user")
                }, status=status.HTTP_404_NOT_FOUND)


class GetJob(APIView):
    """API view to retrieve jobs posted by the authenticated employer."""

    permission_classes = [ProfileCompleted]

    def get(self, request):
        
        user = request.user
        try:
            employer = Employer.objects.get(user=user)
            jobs = (Jobs.objects.filter(employer=employer)
                    .select_related('employer__user')
                    .prefetch_related('questions', 'applyedjobs_set')
                    .order_by('-active', '-posteDate', '-id'))
            serializer = JobSerializer(jobs, many=True)
            data = {"data": serializer.data}
            return Response(data, status=status.HTTP_200_OK)
        except Employer.DoesNotExist:
            return Response(
                {"error": "Employer not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)




class GetAllJob(APIView):
    """API view to retrieve all jobs based on user type."""

    permission_classes = [ProfileCompleted]

    def get(self, request):
        try:
            today = timezone.localdate()

            
            jobs = Jobs.objects.filter(
                active=True
            ).filter(
                Q(applyBefore__isnull=True) | Q(applyBefore__gte=today)
            )

            
            if request.user.user_type == "employer":
                employer = Employer.objects.get(user=request.user)
                jobs = jobs.filter(employer=employer)

            
            jobs = (jobs.select_related('employer__user').prefetch_related('questions', 'applyedjobs_set')
                    .order_by('-posteDate', '-id'))

            serializer = JobSerializer(jobs, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)

        except Employer.DoesNotExist:
            return Response(
                {"error": "Employer profile not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            logger.exception('Request failed')
            return Response({"error": "Something went wrong. Please try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class GetJobDetail(APIView):
    """API view to retrieve details of a specific job."""

    permission_classes = [ProfileCompleted]

    def get(self, request, job_id):
        
        try:
            job = Jobs.objects.select_related('employer',
                                             'employer__user').get(id=job_id)
            serializer = JobSerializer(job, context={'request': request})
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Jobs.DoesNotExist:
            return Response(
                {"error": "Job not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            logger.error(f"Error in GetJobDetail: {str(e)}", exc_info=True)
            return Response(
                {"error": "An error occurred while fetching job details"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class GetApplyedjob(APIView):
    """API view to retrieve applied jobs for the authenticated candidate."""

    permission_classes = [ProfileCompleted]

    def get(self, request):
        
        user = request.user
        try:
            candidate = Candidate.objects.get(user=user)
            own_answers = Prefetch('job__questions__answers', Answer.objects.filter(candidate=candidate).select_related('question'))
            applied_jobs = (ApplyedJobs.objects.filter(candidate=candidate)
                            .select_related('job__employer__user', 'candidate__user')
                            .prefetch_related('updates', 'job__questions', own_answers)
                            .order_by('-applyed_on', '-id'))
            serializer = ApplyedJobSerializer(
                applied_jobs, many=True, context={'request': request}
            )
            # logger.info(f"Serialized applied jobs data: {serializer.data}")
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Candidate.DoesNotExist:
            return Response({"message": "Candidate not found"}, status=404)
        except Exception as e:
            logger.error(f"Error in GetApplyedjob: {str(e)}")
            return Response({"message": "Something went wrong. Please try again."}, status=500)

    def post(self, request, approve_id):
       
        
        return Response({"message": "Chat request approved"},
                        status=status.HTTP_200_OK)









class GetApplicationjob(APIView):
    """API view to retrieve applications for jobs posted by the employer."""

    permission_classes = [ProfileCompleted]

    def get(self, request):
        
        user = request.user
        try:
            employer = Employer.objects.get(user=user)
            # Closed jobs stay in the list so their applicants can still be handled
            jobs = (Jobs.objects.filter(employer=employer)
                    .select_related('employer__user')
                    .prefetch_related('questions__answers', 'applyedjobs_set__candidate__user__education',
                                      'applyedjobs_set__updates')
                    .order_by('-active', '-posteDate', '-id'))



            serializer = ApplicationSerializer(jobs, many=True)
            return Response({'data': serializer.data},
                            status=status.HTTP_200_OK)
        except Exception as e:
            logger.exception('Request failed')
            return Response({'error': "Something went wrong. Please try again."},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class StandardResultsSetPagination(PageNumberPagination):
    """Custom pagination class with configurable page size."""

    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100



def apply_job_filters(queryset, params):
    """Open jobs with this title, company type, mode, type and so on. Words and places: see search.Query."""
    queryset = queryset.filter(Q(applyBefore__isnull=True) | Q(applyBefore__gte=timezone.localdate()))

    # Specific title filter
    title = params.get('title', '').strip()
    if title:
        queryset = queryset.filter(title__icontains=title)

    # Company Type & Product-Based filters
    company_type = params.get('company_type', '').strip()
    if company_type:
        known = {name.lower(): name for name, _ in Jobs.COMPANY_TYPE_CHOICES}
        queryset = queryset.filter(company_type=known.get(company_type.lower(), company_type))

    is_pb = params.get('is_product_based', '').strip().lower()
    if is_pb in ['true', '1', 'yes']:
        queryset = queryset.filter(company_type='Product-based')
    elif is_pb in ['false', '0', 'no']:
        queryset = queryset.exclude(company_type='Product-based')

    # Job Mode (Remote, Hybrid, On Site)
    jobmode = params.get('jobmode', '').strip()
    if jobmode:
        queryset = queryset.filter(jobmode__icontains=jobmode)

    # Job Type (Full Time, Part Time, Contract, Internship)
    jobtype = params.get('jobtype', '').strip()
    if jobtype:
        queryset = queryset.filter(jobtype__icontains=jobtype)

    # Industry
    industry = params.get('industry', '').strip()
    if industry:
        queryset = queryset.filter(industry__icontains=industry)

    # Experience
    experience = params.get('experience', '').strip()
    if experience:
        queryset = queryset.filter(experience__icontains=experience)

    return queryset


def given_number(params, name, low, high):
    """A number from the address bar, or None. Raises ValueError for anything that makes no sense."""
    text = (params.get(name) or '').strip()
    if not text:
        return None
    number = float(text)
    if not low <= number <= high:  # also refuses "nan"
        raise ValueError(name)
    return number


def jobs_near(queryset, lat, lng, radius):
    """Pairs of job id and distance in km (None without a position). With a radius, only the jobs inside it."""
    if radius is not None:
        # A box around the place lets the database skip far-away jobs; the exact distance decides.
        up = radius / 110
        queryset = queryset.filter(latitude__range=(lat - up, lat + up))
        side = up / math.cos(math.radians(min(89.9, abs(lat) + up)))
        if lng - side >= -180 and lng + side <= 180:
            queryset = queryset.filter(longitude__range=(lng - side, lng + side))
    found = [(job_id, calculate_distance_km(lat, lng, job_lat, job_lng))
             for job_id, job_lat, job_lng in queryset.values_list('id', 'latitude', 'longitude')]
    return found if radius is None else [pair for pair in found if pair[1] is not None and pair[1] <= radius]


class JobSearchView(APIView):
    """Open jobs for everyone, with filters, sorting, distance and pages."""

    permission_classes = [AllowAny]
    pagination_class = StandardResultsSetPagination
    default_radius = None
    needs_place = False
    # The id settles ties, so no job is repeated or skipped between two pages.
    ORDERS = {
        'latest': ('-posteDate', '-id'),
        'oldest': ('posteDate', 'id'),
        'title_asc': ('title', 'id'),
        'title_desc': ('-title', '-id'),
    }

    def jobs(self):
        return Jobs.objects.select_related('employer__user').filter(active=True).defer(*search.FIELDS)

    def get(self, request):
        params = request.query_params
        try:
            lat = given_number(params, 'lat', -90, 90)
            lng = given_number(params, 'lng', -180, 180)
            radius = given_number(params, 'radius', 0, 20100)
        except ValueError:
            return Response({"error": "The place or the distance is not valid."}, status=status.HTTP_400_BAD_REQUEST)
        has_place = lat is not None and lng is not None
        if self.needs_place and not has_place:
            return Response(
                {"error": "Latitude ('lat') and longitude ('lng') query parameters are required for nearby jobs."},
                status=status.HTTP_400_BAD_REQUEST
            )

        sort_by = params.get('sort_by')
        paginator = self.pagination_class()
        words = search.Query((params.get('q') or params.get('search') or '').strip())
        typed_place = params.get('location', '').strip()
        place = search.Query(typed_place, field='search_place')
        spot = places.find(typed_place)
        correction = None if spot else place.correction
        # A real city is never "corrected" to another one that has jobs: "Brandon" is not "Brendan"
        in_text = Q() if spot and place.correction else place.condition()
        spot = spot or places.find(place.shown)
        in_place = in_text | Q(**spot.of_jobs()) if spot else in_text
        jobs = words.filter(apply_job_filters(self.jobs(), params))
        # A known city and a distance: every job around it. Else the jobs with this place in their text.
        around = bool(spot and spot.city and radius is not None and not has_place)
        if not around and typed_place:
            jobs = jobs.filter(in_place)
        order = self.ORDERS.get(sort_by, self.ORDERS['latest'])
        if words.patterns and sort_by not in self.ORDERS:
            jobs, order = jobs.annotate(match=words.score()), ('-match', *order)
        jobs = jobs.order_by(*order)
        if around:
            lat, lng = spot.lat, spot.lng
        if has_place or around:
            radius = self.default_radius if radius is None else radius
            found = jobs_near(jobs, lat, lng, radius)
            if around:  # jobs that name the city but have no map position
                found += jobs_near(jobs.filter(in_place, latitude=None), lat, lng, None)
            if sort_by == 'distance' or (radius is not None and sort_by not in self.ORDERS):
                found.sort(key=lambda pair: (pair[1] is None, pair[1] or 0))
            # Only the jobs on this page are loaded in full.
            distances = dict(paginator.paginate_queryset(found, request, view=self))
            jobs = self.jobs().in_bulk(distances)
            page = [jobs[job_id] for job_id in distances if job_id in jobs]
            for job in page:
                job.distance_km = distances[job.id]
        else:
            page = paginator.paginate_queryset(jobs, request, view=self)
        serializer = SearchSerializer(page, many=True, context={'request': request})
        response = paginator.get_paginated_response(serializer.data)
        # Shown as: Showing results for "python developer"
        response.data['corrected'] = {'search': words.correction, 'location': correction}
        # Shown as: Within 50 km of Tampa, Florida
        centre = spot if around else places.nearest(lat, lng) if has_place and radius is not None else None
        response.data['around'] = centre and centre.name
        return response


class RecommendedJobsView(APIView):
    """Open jobs that ask for the skills in the candidate's profile, without the ones they applied for."""

    permission_classes = [ProfileCompleted]
    LIMIT = 6

    def get(self, request):
        candidate = Candidate.objects.filter(user=request.user).first()
        if candidate is None:
            return Response({'message': 'Only candidates get job suggestions.'}, status=status.HTTP_403_FORBIDDEN)
        jobs = search.open_jobs().select_related('employer__user').exclude(applyedjobs__candidate=candidate)
        found = search.jobs_for(own_skills(candidate), jobs, self.LIMIT)
        data = SearchSerializer(found, many=True, context={'request': request}).data
        return Response([{**job, 'matched_skills': item.matched_skills} for job, item in zip(data, found)])


class NearbyJobsView(JobSearchView):
    """Open jobs around a place, the closest first."""

    default_radius = 50
    needs_place = True


class ProductBasedJobsView(JobSearchView):
    """Open jobs at product-based companies."""

    def jobs(self):
        return super().jobs().filter(company_type='Product-based')


class JobAutocompleteView(APIView):
    """API view for job autocomplete suggestions across titles, companies, locations, and product tags."""

    permission_classes = [AllowAny]

    def get(self, request):
        query = request.query_params.get('q', '').strip()
        if not query or len(query) < 2:
            return Response([], status=status.HTTP_200_OK)

        suggestions = []
        try:
            today = timezone.localdate()
            active_jobs = Jobs.objects.filter(active=True).filter(
                Q(applyBefore__isnull=True) | Q(applyBefore__gte=today)
            )

            # 1. Matching Job Titles
            titles = active_jobs.filter(title__icontains=query).values_list('title', flat=True).distinct()[:5]
            for t in titles:
                if t:
                    suggestions.append({'type': 'title', 'value': t})

            if not titles:  # misspelled, or in another form
                words = search.Query(query)
                if words.patterns:
                    found = words.filter(active_jobs).annotate(match=words.score()).order_by('-match', '-posteDate')
                    for t in list(dict.fromkeys(found.values_list('title', flat=True)[:20]))[:5]:
                        if t:
                            suggestions.append({'type': 'title', 'value': t})

            # 2. Matching Company / Employer names
            employers = active_jobs.filter(
                employer__user__full_name__icontains=query
            ).values_list('employer__user__full_name', flat=True).distinct()[:4]
            for emp in employers:
                if emp:
                    suggestions.append({'type': 'company', 'value': emp})

            # 3. Matching Locations (city or location)
            cities = active_jobs.filter(
                Q(city__icontains=query) | Q(location__icontains=query)
            ).values_list('city', 'location').distinct()[:20]
            job_places = [
                place for pair in cities for place in pair
                if place and query.lower() in place.lower()
            ]
            found_places = list(dict.fromkeys(job_places))[:3]
            if request.query_params.get('cities'):  # the location field also offers cities without a job
                cities = places.suggest(query)
                # "Tampa, FL" of a job is already offered as "Tampa, Florida"
                found_places = cities + [name for name in found_places if getattr(places.find(name), 'name', name) not in cities]
            for place in found_places:
                suggestions.append({'type': 'location', 'value': place})

            # 4. Product-based tag suggestion
            if 'product'.startswith(query.lower()) or 'prod'.startswith(query.lower()):
                suggestions.append({'type': 'filter', 'value': 'Product-based', 'filter': 'company_type=Product-based'})

        except Exception as e:
            logger.error(f"Error fetching suggestions: {str(e)}")

        return Response(suggestions[:12], status=status.HTTP_200_OK)



class GetJobStatus(APIView):
    """API view to manage job activation/deactivation status."""

    permission_classes = [ProfileCompleted]

    def post(self, request, job_id):
        
        action = request.data.get('action')
        try:
            job = Jobs.objects.get(id=job_id)

            if job.employer.user != request.user and not request.user.is_staff:
                return Response(
                    {"error": "You don't have permission to modify this job"},
                    status=status.HTTP_403_FORBIDDEN
                )

            if action == 'deactivate':
                job.active = False
                message = "Job deactivated successfully"
            elif action == 'activate':
                if job.is_closed:
                    return Response(
                        {"error": "The last date to apply has passed. Edit the job and choose a later date first."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                job.active = True
                message = "Job activated successfully"
            else:
                return Response(
                    {"error": "Invalid action. Use 'activate' or 'deactivate'"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            job.save()
            serializer = JobSerializer(job, context={'request': request})
            return Response({
                "message": message,
                "job": serializer.data
            }, status=status.HTTP_200_OK)

        except Jobs.DoesNotExist:
            return Response({"error": "Job not found"},
                            status=status.HTTP_404_NOT_FOUND)


class SavejobStatus(APIView):
    """API view to manage saving/unsaving jobs for candidates."""

    permission_classes = [ProfileCompleted]

    def post(self, request, job_id):
        
        action = request.data.get('action')
        user = request.user

        if action not in ['save', 'unsave']:
            return Response(
                {"error": "Invalid action. Use 'save' or 'unsave'"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            job = get_object_or_404(Jobs, id=job_id)
            candidate = get_object_or_404(Candidate, user=user)

            if action == 'save':
                saved_job, created = SavedJobs.objects.get_or_create(
                    candidate=candidate,
                    job=job
                )
                return Response(
                    {"message": ("Job saved successfully" if created
                                else "Job already saved")},
                    status=(status.HTTP_201_CREATED if created
                            else status.HTTP_200_OK)
                )

            elif action == 'unsave':
                deleted_count, _ = SavedJobs.objects.filter(
                    candidate=candidate,
                    job=job
                ).delete()
                if deleted_count > 0:
                    return Response(
                        {"message": "Job unsaved successfully"},
                        status=status.HTTP_200_OK
                    )
                return Response(
                    {"message": "Job was not saved"},
                    status=status.HTTP_200_OK
                )

        except Exception as e:
            logger.exception('Request failed')
            return Response(
                {"error": "Something went wrong. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class CheckJobSaveStatus(APIView):
    """API view to check if a job is saved by the authenticated candidate."""

    permission_classes = [ProfileCompleted]

    def get(self, request, job_id):
       
        user = request.user
        try:
            job = Jobs.objects.get(id=job_id)
            candidate = Candidate.objects.get(user=user)
            is_saved = SavedJobs.objects.filter(candidate=candidate,
                                               job=job).exists()
            return Response({"is_saved": is_saved},
                            status=status.HTTP_200_OK)
        except Jobs.DoesNotExist:
            return Response({"error": "Job not found"},
                            status=status.HTTP_404_NOT_FOUND)
        except Candidate.DoesNotExist:
            return Response({"error": "Candidate not found"},
                            status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            logger.exception('Request failed')
            return Response({"error": "Something went wrong. Please try again."},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class SavedJobsView(APIView):
    """API view to retrieve saved jobs for the authenticated candidate."""

    permission_classes = [ProfileCompleted]

    def get(self, request):
        
        try:
            candidate = get_object_or_404(Candidate, user=request.user)
            saved_jobs = (SavedJobs.objects.filter(candidate=candidate).select_related('job__employer__user')
                          .prefetch_related('job__questions', 'job__applyedjobs_set').order_by('-id'))
            serializer = SavedJobSerializer(saved_jobs, many=True)
            return Response(
                {"data": serializer.data},
                status=status.HTTP_200_OK
            )
        except Exception as e:
            logger.exception('Request failed')
            return Response(
                {"error": "Something went wrong. Please try again."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


# What the candidate reads when the status changes
STATUS_NEWS = {
    'Application Send': 'Your application for {job} was sent.',
    'Application Viewed': 'The employer opened your application for {job}.',
    'Resume Viewed': 'The employer read your resume for {job}.',
    'Pending': 'Your application for {job} is in review.',
    'ShortListed': 'Good news! You are shortlisted for {job}.',
    'Interview Scheduled': 'You have an interview for {job}. See Interviews for the time.',
    'Accepted': 'Congratulations! You are selected for {job}.',
    'Rejected': 'You were not selected for {job} this time.',
    'Interview Cancelled': 'Your interview for {job} was cancelled.',
}


class ApplicationStatusView(APIView):
    """API view to update the status of a job application."""

    permission_classes = [ProfileCompleted]

    def post(self, request, job_id):
       
        action = request.data.get('status')
        selected_job_id = request.data.get('job_id')
        candidate_id = request.data.get('candidate_id')
        if action not in dict(ApplyedJobs.STATUS_CHOICES):
            return Response({"error": "Invalid status"},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            applied_job = ApplyedJobs.objects.get(
                candidate_id=candidate_id, job_id=selected_job_id,
                job__employer__user=request.user
            )
            job_name = applied_job.job.title
            receiver = applied_job.candidate.user

            if applied_job:
                # Looking again must not undo a decision or repeat a notification.
                looked = ['Application Send', 'Application Viewed', 'Resume Viewed']
                only_looking = action in looked and (
                    applied_job.status not in looked or looked.index(action) < looked.index(applied_job.status))
                if only_looking or action == applied_job.status:
                    return Response({"message": "No change", "status": applied_job.status},
                                    status=status.HTTP_200_OK)
                applied_job.status = action
                applied_job.save()

                notify_user(receiver, STATUS_NEWS[action].format(job=job_name))
                if action == 'Accepted':
                    queue_mail(send_acceptance_mail, receiver.email, request.user.full_name, job_name)
                return Response({"message": "Status changed", "status": action},
                                status=status.HTTP_200_OK)
            return Response({"message": "No job available"},
                            status=status.HTTP_204_NO_CONTENT)
        except ApplyedJobs.DoesNotExist:
            return Response({"error": "Job application not found"},
                            status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            logger.exception('Request failed')
            return Response({"error": "Something went wrong. Please try again."},
                            status=status.HTTP_400_BAD_REQUEST)


class GetQuestions(APIView):
    """API view to retrieve questions for a specific job."""

    permission_classes = [ProfileCompleted]

    def get(self, request, job_id):
        
        try:
            questions = Question.objects.filter(job=job_id)
            serializer = QuestionSerializer(questions, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Exception:
            return Response(status=status.HTTP_203_NON_AUTHORITATIVE_INFORMATION)



class Applyjob(APIView):
    """API view to handle job application submission by candidates."""

    permission_classes = [ProfileCompleted]

    def post(self, request, job_id):
        
        user = request.user
        try:
            job = Jobs.objects.get(id=job_id)
            employer = User.objects.get(id=job.employer.user.id)
            candidate = Candidate.objects.get(user=user)
            if ApplyedJobs.objects.filter(candidate=candidate,
                                          job=job).exists():
                return Response(
                    {'message': 'You have already applied for this job.'},
                    status=status.HTTP_200_OK
                )

            if not job.active or job.is_closed:
                return Response({'message': 'This job is closed and no longer accepts applications.'},
                                status=status.HTTP_400_BAD_REQUEST)

            given = request.data.get('answers') or []
            given = {str(item.get('question')): item.get('answer_text')
                     for item in given if isinstance(item, dict)} if isinstance(given, list) else {}
            try:
                answers = {question: question.check_answer(given.get(str(question.id)))
                           for question in job.questions.all()}
            except ValueError as problem:
                return Response({'message': str(problem)}, status=status.HTTP_400_BAD_REQUEST)

            with transaction.atomic():  # the application and its answers, or nothing
                ApplyedJobs.objects.create(candidate=candidate, job=job)
                for question, answer in answers.items():
                    if answer:
                        Answer.objects.update_or_create(
                            candidate=candidate, question=question,
                            defaults={'answer_text': answer, 'question_text': question.text})
            message = f"{candidate.user.full_name} applied for your job {job.title}."
            notify_user(employer, message)
            return Response(
                {'message': 'You have successfully applied for the job.'},
                status=status.HTTP_200_OK
            )
        except Jobs.DoesNotExist:
            return Response({'message': 'Job not found.'},
                            status=status.HTTP_404_NOT_FOUND)
        except Candidate.DoesNotExist:
            return Response({'message': 'Candidate not found.'},
                            status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            logger.exception('Request failed')
            return Response({'message': "Something went wrong. Please try again."},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)





class GetApproveView(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request, candidate_id, employer_id):
        try:
            approvals = Approvals.objects.get(
                Q(candidate__user=request.user) | Q(employer__user=request.user),
                candidate_id=candidate_id, employer_id=employer_id
            )
            serializer = ApprovalsSerializer(approvals)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Approvals.DoesNotExist:
            return Response({"error": "Approval not found"}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            logger.exception('Request failed')
            return Response({"error": "Something went wrong. Please try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class ChatApprovalView(APIView):
    """A candidate asks to chat; the employer approves or rejects."""
    permission_classes = [ProfileCompleted]

    def post(self, request, approvalId):
        action = request.data.get('action')
        if action not in ('requested', 'approved', 'rejected'):
            return Response({"error": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            approval = Approvals.objects.get(id=approvalId)
        except Approvals.DoesNotExist:
            return Response({"error": "Approval not found"}, status=status.HTTP_404_NOT_FOUND)
        candidate_user = approval.candidate.user
        employer_user = approval.employer.user
        if request.user != (candidate_user if action == 'requested' else employer_user):
            return Response({"error": "You don't have permission to do this"},
                            status=status.HTTP_403_FORBIDDEN)

        if action == 'requested':
            if approval.is_approved:
                return Response({"message": "This chat is already approved"}, status=status.HTTP_200_OK)
            approval.message = (request.data.get('message') or '').strip()
            approval.requested_at = timezone.now()
            receiver = employer_user
            text = f"{candidate_user.full_name} would like to chat with you: {approval.message}"
        else:
            receiver = candidate_user
            text = (f"{employer_user.full_name} approved your chat request. You can now send messages."
                    if action == 'approved' else
                    f"{employer_user.full_name} declined your chat request.")
        approval.is_requested = action == 'requested'
        approval.is_approved = action == 'approved'
        approval.is_rejected = action == 'rejected'
        approval.save()

        room = f'chat_{approval.candidate_id}_{approval.employer_id}'
        notify_user(receiver, text, sender=request.user.full_name, chat_id=room)
        push(room, {'type': 'chat_approval'})  # refreshes an open chat window
        return Response({"message": "Approval status updated successfully"}, status=status.HTTP_200_OK)

@api_view(['GET'])
@permission_classes([ProfileCompleted])
def check_application(request, job_id):
    has_applied = ApplyedJobs.objects.filter(job_id=job_id, candidate__user=request.user).exists()
    return Response({"has_applied": has_applied})












































































































def csrf_token_view(request):
    """Return the CSRF token for the request.

    Args:
        request: HTTP request object.

    Returns:
        JsonResponse: Response containing the CSRF token.
    """
    token = get_token(request)
    return JsonResponse({'csrfToken': token})


