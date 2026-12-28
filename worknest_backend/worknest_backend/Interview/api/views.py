from datetime import timedelta
from zoneinfo import ZoneInfo
from modulefinder import test
from django.utils import timezone
from django.conf import settings
from django.http import HttpResponse
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from .serializer import SheduleInterviewSerializer, InterviewSheduleSerializer
from user_account.models import Employer, Candidate, User
from Interview.models import InterviewShedule
from Empjob.models import Jobs, ApplyedJobs
from chat.models import Notifications
from chat.utils import notify_user
from Interview import video
from rest_framework.permissions import AllowAny
from user_account.access import ProfileCompleted
from Interview.tasks import send_shedule_mail, cancell_shedule_mail, send_acceptance_mail
import logging

logger = logging.getLogger(__name__)

# Keep in step with Components/Interview/DateTime.jsx in the frontend.
OPENS_BEFORE = timedelta(minutes=10)
MISSED_AFTER = timedelta(minutes=15)


def when_text(date, zone_name=None):
    """The time as the employer sees it, with the zone named: "31 Dec 2026, 5:10 PM IST"."""
    try:
        zone = ZoneInfo(str(zone_name or settings.TIME_ZONE))
    except (KeyError, ValueError, OSError):
        zone = ZoneInfo(settings.TIME_ZONE)
    local = date.astimezone(zone)
    return f"{local.day} {local:%b %Y}, {local.hour % 12 or 12}:{local:%M %p %Z}"


def queue_mail(task, *args):
    """Emails are extra: a stopped mail queue must not undo a saved interview."""
    try:
        task.delay(*args)
    except Exception:
        logger.exception("Could not queue %s", task.name)


def send_join_link(interview):
    """Tell the candidate that the room is open. The link always points to our own room page."""
    text = (f"Your interview for {interview.job.title} with "
            f"{interview.employer.user.full_name} is starting. Join: /interview/{interview.id}")
    user = interview.candidate.user
    recent = Notifications.objects.filter(
        user=user, message=text, created_at__gte=timezone.now() - timedelta(minutes=10)).first()
    return recent or notify_user(user, text, sender=interview.employer.user.full_name)


class InterviewSheduleView(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        logger.info("Scheduling interview")
        user = request.user
        try:
            employer = Employer.objects.get(user=user)
            candidate_id = request.data.get('candidate')
            job_id = request.data.get('job')
            application_id = request.data.get('application_id')
            date = request.data.get('date')
            candidate = Candidate.objects.get(id=candidate_id)
            job = Jobs.objects.get(id=job_id, employer=employer)
            applyed_job = ApplyedJobs.objects.get(id=application_id, candidate=candidate, job=job)
            email = candidate.user.email
            title = job.title
            username = employer.user.full_name
            logger.info(f"Scheduling interview: email={email}, date={date}, username={username}, title={title}")
        except Candidate.DoesNotExist:
            logger.error("Candidate not found")
            return Response({"message": "Candidate not found"}, status=status.HTTP_404_NOT_FOUND)
        except Jobs.DoesNotExist:
            logger.error("Job not found")
            return Response({"message": "Job not found"}, status=status.HTTP_404_NOT_FOUND)
        except Employer.DoesNotExist:
            logger.error("Employer not found")
            return Response({"message": "Employer not found"}, status=status.HTTP_404_NOT_FOUND)
        except ApplyedJobs.DoesNotExist:
            logger.error("Application not found")
            return Response({"message": "Application not found"}, status=status.HTTP_404_NOT_FOUND)

        serializer = SheduleInterviewSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            interview = serializer.save()
            logger.info(f"Interview created: {interview.id}")

            # Update AppliedJobs status
            applyed_job.status = "Interview Scheduled"
            applyed_job.save()

            when = when_text(interview.date, request.data.get('time_zone'))
            queue_mail(send_shedule_mail, email, when, username, title)
            notify_user(candidate.user, f"Interview scheduled for {title} on {when}", sender=username)

            return Response(serializer.data, status=status.HTTP_201_CREATED)
        logger.error(f"Serializer errors: {serializer.errors}")
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
    

class getShedulesView(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request):
        user = request.user
        logger.info(f"getShedulesView: User {user}")
       
        try:
            try:
                candidate = Candidate.objects.get(user=user)
                schedules = InterviewShedule.objects.filter(candidate=candidate, active=True)
            except Candidate.DoesNotExist:
                employer = Employer.objects.get(user=user)
                schedules = InterviewShedule.objects.filter(employer=employer, active=True)

            logger.info(f"Fetched {schedules.count()} active schedules for user {user}")
            serializer = InterviewSheduleSerializer(schedules, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except (Candidate.DoesNotExist, Employer.DoesNotExist):
            return Response({"message": "User is neither a candidate nor an employer"}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            logger.error(f"Error: {e}")
            return Response({"message": "Something went wrong. Please try again."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class InterviewStatusView(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request, interview_id):
        action = request.data.get('action')
        user=request.user
        
        logger.info(f"InterviewStatusView: Processing POST request for interview ID {interview_id} with action {action}")
        try:
            interview = InterviewShedule.objects.get(id=interview_id)
            is_candidate = interview.candidate.user_id == user.id
            is_employer = interview.employer.user_id == user.id
            if not (is_candidate or is_employer):
                raise InterviewShedule.DoesNotExist("not a participant")
            if action in ('Accepted', 'Rejected') and not is_employer:
                return Response({"message": "Only the employer can decide the result"},
                                status=status.HTTP_403_FORBIDDEN)
            job = Jobs.objects.get(id=interview.job_id)
            candidate = Candidate.objects.get(id=interview.candidate_id)
            applyedjobs = ApplyedJobs.objects.get(candidate=candidate, job=job)
            logger.info(f"Interview: {interview}, Job: {job}, Candidate: {candidate}, AppliedJobs: {applyedjobs}")
        except (Jobs.DoesNotExist, Candidate.DoesNotExist, InterviewShedule.DoesNotExist, ApplyedJobs.DoesNotExist) as e:
            logger.error(f"Required data not found: {str(e)}")
            return Response({"message": "Something went wrong"}, status=status.HTTP_404_NOT_FOUND)

        closed = interview.status in ('Accepted', 'Rejected', 'Canceled')
        if action == 'Missed':
            too_early = timezone.now() < interview.date + MISSED_AFTER
            if interview.attended or too_early or interview.status not in ('Upcoming', 'You missed'):
                return Response({"message": "This interview was not missed"}, status=status.HTTP_409_CONFLICT)
        if action == 'Completed' and closed:
            return Response({"message": f"This interview is already {interview.status.lower()}"},
                            status=status.HTTP_409_CONFLICT)
        previous_status = interview.status

        if action == 'Accepted':
            interview.status = 'Accepted'
            message = f"Congratulations! You have been selected for the job {job.title}."
            applyedjobs.status = 'Accepted'
        elif action == 'Rejected':
            interview.status = 'Rejected'
            message = f"Sorry, you have been rejected for the job {job.title}."
            applyedjobs.status = 'Rejected'
        elif action == 'Completed' and is_employer:
            interview.status = 'Completed'
            message = f"Your interview for {job.title} is complete. The employer will share the result here."

        elif action == 'Completed':
            interview.status = 'Completed'
            message = f"Great job completing your interview for the '{job.title}' position! We encourage you to follow up with the employer regarding the next steps."

                    
        elif action == 'Missed':
            interview.selected =True
            interview.status = 'You missed'
            message = f"You missed your interview for the job '{job.title}'. Please contact the employer for further steps."


        else:
            logger.error(f"Invalid action: {action}")
            return Response({"message": "Invalid action"}, status=status.HTTP_400_BAD_REQUEST)

        # interview.active = False  # Prevent Celery task from processing
        interview.save()
        applyedjobs.save()

        if interview.status != previous_status:
            notify_user(candidate.user, message, sender=interview.employer.user.full_name)
            if action == 'Accepted':
                queue_mail(send_acceptance_mail, candidate.user.email, interview.employer.user.full_name, job.title)

        return Response({"message": "Status changed"}, status=status.HTTP_200_OK)
    

from celery import shared_task # type: ignore

class CancelApplicationView(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        user = request.user
        try:
            employer = Employer.objects.get(user=user)
        except Employer.DoesNotExist:
            return Response({"message": "Employer not found"}, status=status.HTTP_404_NOT_FOUND)

        candidate_id = request.data.get('candidate_id')
        job_id = request.data.get('job_id')

        try:
            job = Jobs.objects.get(id=job_id, employer=employer)
            candidate = Candidate.objects.get(id=candidate_id)
            
            # Get the latest active interview
            latest_interview = InterviewShedule.objects.filter(
                job=job_id,
                candidate=candidate_id,
                active=True
            ).order_by('-date').first()

            if not latest_interview:
                return Response({"message": "No active interview found"}, status=status.HTTP_404_NOT_FOUND)

            # Prevent cancellation if interview was attended or in final state
            if latest_interview.attended:
                return Response(
                    {"message": "Cannot cancel interview. The interview has already been attended."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            if latest_interview.status in ['Completed', 'Selected', 'Rejected', 'Accepted']:
                return Response(
                    {"message": f"Cannot cancel interview. Interview status is {latest_interview.status}."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Update the application status
            try:
                applied_job = ApplyedJobs.objects.get(candidate=candidate_id, job=job_id)
                applied_job.status = 'Interview Cancelled'
                applied_job.save()
            except ApplyedJobs.DoesNotExist:
                logger.error(f"No application found for candidate {candidate_id} and job {job_id}")
                return Response(
                    {"message": "No application found for this candidate and job"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Mark interview as cancelled
            latest_interview.active = False
            latest_interview.status = "Canceled"
            latest_interview.save()

            when = when_text(latest_interview.date, request.data.get('time_zone'))
            notify_user(candidate.user, f'Interview for {job.title} scheduled on {when} has been cancelled.',
                        sender=employer.user.full_name)
            queue_mail(cancell_shedule_mail, candidate.user.email, when,
                       employer.user.full_name, job.title)

            return Response(
                {"message": "Interview cancelled successfully"},
                status=status.HTTP_200_OK
            )

        except (Jobs.DoesNotExist, Candidate.DoesNotExist) as e:
            logger.error(f"Error: {str(e)}")
            return Response(
                {"message": "Candidate or Job not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            logger.error(f"Unexpected error: {str(e)}")
            return Response(
                {"message": "An unexpected error occurred"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        
################ INTERVIEW JOIN STATUS TRACKING



def find_interview(user, interview_id):
    """The interview, if this user takes part in it."""
    interview = (InterviewShedule.objects
                 .select_related('job', 'candidate__user', 'employer__user')
                 .filter(id=interview_id).first())
    if interview and user.id in (interview.candidate.user_id, interview.employer.user_id):
        return interview
    return None


class InterviewRoomView(APIView):
    """Everything the browser needs to enter the video room of one interview."""
    permission_classes = [ProfileCompleted]

    def post(self, request, interview_id):
        user = request.user
        interview = find_interview(user, interview_id)
        if not interview:
            return Response({"message": "Interview not found"}, status=status.HTTP_404_NOT_FOUND)
        if not interview.active or interview.status != 'Upcoming':
            return Response({"message": "This interview is no longer open"}, status=status.HTTP_409_CONFLICT)
        if timezone.now() < interview.date - OPENS_BEFORE:
            return Response({"message": "The room opens 10 minutes before the interview",
                             "date": interview.date}, status=status.HTTP_409_CONFLICT)
        if not video.is_configured():
            logger.error("ZEGO_APP_ID or ZEGO_SERVER_SECRET is missing or invalid")
            return Response({"message": "Video interviews are not set up yet. Please contact support."},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)

        is_employer = user.id == interview.employer.user_id
        if is_employer:
            send_join_link(interview)
        user_id = f'user-{user.id}'
        return Response({
            'app_id': settings.ZEGO_APP_ID,
            'token': video.create_token(user_id),
            'room_id': video.room_id(interview),
            'user_id': user_id,
            'user_name': user.full_name,
            'role': 'employer' if is_employer else 'candidate',
            'job_title': interview.job.title,
        })


class InterviewJoinStatus(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request, interview_id):
        interview = find_interview(request.user, interview_id)
        if not interview:
            return Response({"message": "Interview not found"}, status=status.HTTP_404_NOT_FOUND)
        if request.user.id == interview.employer.user_id:
            return Response({"message": "Employer joined the interview"}, status=status.HTTP_200_OK)
        if timezone.now() < interview.date - OPENS_BEFORE:
            return Response({"message": "This interview has not started yet"}, status=status.HTTP_409_CONFLICT)
        interview.attended = True
        interview.save(update_fields=['attended'])
        return Response({"message": "Candidate joined the interview"}, status=status.HTTP_200_OK)


class InterviewLinkSend(APIView):
    """Lets the employer send the room link again."""
    permission_classes = [ProfileCompleted]

    def post(self, request, interview_id):
        interview = find_interview(request.user, interview_id)
        if not interview or request.user.id != interview.employer.user_id:
            return Response({"message": "Interview not found"}, status=status.HTTP_404_NOT_FOUND)
        notification = send_join_link(interview)
        return Response({"message": "Interview link sent successfully", "notification_id": notification.id},
                        status=status.HTTP_200_OK)


def testView(request):
    test.delay()
    return HttpResponse("Done")