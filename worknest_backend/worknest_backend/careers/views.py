import logging
from datetime import timedelta

import stripe
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from user_account.access import ProfileCompleted
from rest_framework.response import Response
from rest_framework.views import APIView

from Empjob.models import Jobs
from payment.services import PaymentOnTheWay, day
from payment.views import PAYMENT_ON_THE_WAY
from user_account.models import Candidate
from . import ai, billing
from .models import CandidateSubscription, SkillCheck
from .resume import ResumeProblem, keyword_check, read_resume

logger = logging.getLogger(__name__)

FREE_CHECKS = 3
PRO_CHECKS = 100
PAYMENT_DOWN = {'message': 'The payment service is not available right now. You have not been charged. Please try again later.'}


def candidate_of(request):
    candidate = Candidate.objects.select_related('user').filter(user=request.user).first()
    if not candidate:
        raise PermissionDenied('This page is for candidates.')
    return candidate


def used_this_month(candidate):
    now = timezone.now()
    counted = Q(result__isnull=False) | Q(created_at__gte=now - timedelta(minutes=5))  # finished, or still running
    return SkillCheck.objects.filter(
        counted, candidate=candidate, created_at__gte=now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)).count()


def allowance(candidate):
    subscription = CandidateSubscription.objects.filter(candidate=candidate).first()
    is_pro = bool(subscription and subscription.is_pro)
    limit = PRO_CHECKS if is_pro else FREE_CHECKS
    return {'is_pro': is_pro, 'limit': limit, 'left': max(0, limit - used_this_month(candidate))}


def check_data(check):
    return {'id': check.id, 'job_id': check.job_id, 'job_title': check.job_title, 'used_ai': check.used_ai,
            'created_at': check.created_at, **check.result}


class SkillCheckView(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request):
        candidate = candidate_of(request)
        checks = SkillCheck.objects.filter(candidate=candidate, result__isnull=False)[:10]
        return Response({'has_resume': bool(candidate.resume), 'ai_available': ai.is_available(),
                         **allowance(candidate), 'checks': [check_data(check) for check in checks]})

    def post(self, request):
        candidate = candidate_of(request)
        job = None
        if request.data.get('job_id'):
            job = Jobs.objects.filter(id=request.data['job_id'], active=True).first() \
                if str(request.data['job_id']).isdigit() else None
            if not job:
                return Response({'message': 'This job is no longer open.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            text = read_resume(candidate)
        except ResumeProblem as problem:
            return Response({'message': str(problem)}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            Candidate.objects.select_for_update().get(pk=candidate.pk)  # clicks at the same time wait here
            if not allowance(candidate)['left']:
                return Response({'message': 'You have used all your resume checks for this month.', 'limit_reached': True},
                                status=status.HTTP_403_FORBIDDEN)
            check = SkillCheck.objects.create(candidate=candidate, job=job, job_title=(job.title or '') if job else '')
        try:
            result = ai.ai_check(candidate, text, job) if ai.is_available() and request.data.get('use_ai') is True else None
            check.used_ai = result is not None
            check.result = result or keyword_check(candidate, text, job)
            check.save()
        except Exception:
            check.delete()  # a failed check does not count
            raise
        return Response({'check': check_data(check), **allowance(candidate)}, status=status.HTTP_201_CREATED)


class PlanView(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request):
        """With ?refresh=1 (back from the payment page) Stripe is asked first."""
        candidate = candidate_of(request)
        mine = CandidateSubscription.objects.filter(candidate=candidate)
        billing.expire(mine)  # also works when the hourly task is not running
        subscription = mine.first()
        given = bool(subscription and subscription.status == subscription.GIVEN)
        prices = None
        if billing.is_available():
            try:
                prices = billing.prices()['amounts']
                if subscription and request.query_params.get('refresh'):
                    billing.refresh(subscription)
            except stripe.StripeError:
                logger.exception('Stripe could not be asked about the plan')
        return Response({
            **allowance(candidate), 'free_checks': FREE_CHECKS, 'pro_checks': PRO_CHECKS, 'prices': prices,
            'status': subscription.status if subscription else '',
            'on_hold': bool(subscription and subscription.on_hold),
            'ends': subscription.current_period_end if subscription else None,
            'cancelled': bool(subscription and subscription.cancel_at_period_end),
            'given': given,
            'renews': bool(subscription and subscription.status in subscription.ACTIVE
                           and not subscription.cancel_at_period_end),
            'can_manage': bool(subscription and subscription.is_pro and not given and billing.is_available()),
        })


class CheckoutView(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        candidate = candidate_of(request)
        currency = request.data.get('currency', 'INR')
        if currency not in ('INR', 'USD'):
            return Response({'message': 'Please choose rupees or dollars.'}, status=status.HTTP_400_BAD_REQUEST)
        if not billing.is_available():
            return Response({'message': 'Card payments are not set up on this site yet.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        given = CandidateSubscription.objects.filter(candidate=candidate, status=CandidateSubscription.GIVEN).first()
        if given and given.is_pro:
            return Response({'message': f'You have Pro until {day(given.current_period_end)}. You can buy it when that has ended.'},
                            status=status.HTTP_409_CONFLICT)
        try:
            subscription = billing.refresh(billing.customer_of(candidate))
            if subscription.on_hold:
                return Response({'message': 'Your plan is on hold. Please contact support before paying.'},
                                status=status.HTTP_403_FORBIDDEN)
            if subscription.status in (*CandidateSubscription.ACTIVE, CandidateSubscription.PAID, 'past_due', 'unpaid', 'paused'):
                return Response({'message': 'You already have this plan. You can buy the next month when it has ended.'},
                                status=status.HTTP_409_CONFLICT)
            return Response(billing.start_checkout(subscription, currency))
        except PaymentOnTheWay:
            return Response(PAYMENT_ON_THE_WAY, status=status.HTTP_409_CONFLICT)
        except stripe.StripeError:
            logger.exception('Could not open the payment page for candidate %s', candidate.pk)
            return Response(PAYMENT_DOWN, status=status.HTTP_502_BAD_GATEWAY)


class ManagePlanView(APIView):
    """What the candidate paid for a plan that is running."""
    permission_classes = [ProfileCompleted]

    def get(self, request):
        subscription = CandidateSubscription.objects.filter(candidate=candidate_of(request)).first()
        if not (subscription and subscription.is_at_stripe and subscription.is_pro and billing.is_available()):
            return Response({'message': 'You do not have a paid plan.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            return Response(billing.details(subscription))
        except stripe.StripeError:
            logger.exception('Stripe could not be asked about plan %s', subscription.pk)
            return Response({'message': 'The payment service is not available right now. Please try again later.'},
                            status=status.HTTP_502_BAD_GATEWAY)


class StripeWebhook(APIView):
    """Stripe reports payments, renewals and cancellations here. Only signed messages count."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        if not settings.STRIPE_WEBHOOK_SECRET:
            return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            event = billing.client().construct_event(
                request.body, request.headers.get('Stripe-Signature', ''), settings.STRIPE_WEBHOOK_SECRET)
        except (ValueError, stripe.SignatureVerificationError):
            return Response(status=status.HTTP_400_BAD_REQUEST)
        billing.handle_event(event.to_dict())  # an error here answers 500, and Stripe sends the event again
        return Response({'received': True})
