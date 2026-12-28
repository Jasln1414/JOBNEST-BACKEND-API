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
from payment.services import day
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
        price = None
        if billing.is_available():
            try:
                price = billing.price()
                if subscription and request.query_params.get('refresh'):
                    billing.refresh(subscription)
            except stripe.StripeError:
                logger.exception('Stripe could not be asked about the plan')
        return Response({
            **allowance(candidate), 'free_checks': FREE_CHECKS, 'pro_checks': PRO_CHECKS, 'price': price,
            'status': subscription.status if subscription else '',
            'on_hold': bool(subscription and subscription.on_hold),
            'ends': subscription.current_period_end if subscription else None,
            'cancelled': bool(subscription and subscription.cancel_at_period_end),
            'given': given,
            'can_manage': bool(subscription and subscription.stripe_subscription_id and billing.is_available()
                               and subscription.status not in (subscription.GIVEN, subscription.EXPIRED)),
        })


class CheckoutView(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        candidate = candidate_of(request)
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
            if subscription.status in (*CandidateSubscription.ACTIVE, 'past_due', 'unpaid', 'paused'):
                return Response({'message': 'You already have this plan. Use "Manage plan" to change it.'},
                                status=status.HTTP_409_CONFLICT)
            return Response(billing.start_checkout(subscription))
        except stripe.StripeError:
            logger.exception('Could not open the payment page for candidate %s', candidate.pk)
            return Response(PAYMENT_DOWN, status=status.HTTP_502_BAD_GATEWAY)


class ManagePlanView(APIView):
    """The candidate's own plan: the card, the bills, stopping it and taking that back."""
    permission_classes = [ProfileCompleted]

    def subscription(self, request):
        found = CandidateSubscription.objects.filter(candidate=candidate_of(request)).exclude(
            stripe_subscription_id='').exclude(status__in=(CandidateSubscription.GIVEN, CandidateSubscription.EXPIRED)).first()
        return found if billing.is_available() else None

    def answer(self, request, work):
        subscription = self.subscription(request)
        if not subscription:
            return Response({'message': 'You do not have a paid plan.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            return work(subscription)
        except stripe.InvalidRequestError:
            logger.exception('Stripe refused a change of plan %s', subscription.pk)
            return Response({'message': 'This is not possible for your plan now. Please reload the page.'},
                            status=status.HTTP_400_BAD_REQUEST)
        except stripe.StripeError:
            logger.exception('Stripe could not be asked about plan %s', subscription.pk)
            return Response({'message': 'The payment service is not available right now. Please try again later.'},
                            status=status.HTTP_502_BAD_GATEWAY)

    def get(self, request):
        return self.answer(request, lambda subscription: Response(billing.details(subscription)))

    def post(self, request):
        action = request.data.get('action')
        if action not in ('cancel', 'keep'):
            return Response({'message': 'Unknown action.'}, status=status.HTTP_400_BAD_REQUEST)

        def change(subscription):
            billing.set_cancelled(subscription, action == 'cancel')
            return Response({'cancelled': subscription.cancel_at_period_end, 'ends': subscription.current_period_end})
        return self.answer(request, change)


class ChangeCardView(ManagePlanView):
    def get(self, request):
        return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def post(self, request):
        """Without a session a form for the card is opened; with one, the card that was entered is used."""
        session = str(request.data.get('session_id') or '')

        def change(subscription):
            if not session:
                return Response(billing.start_card_change(subscription))
            if not billing.finish_card_change(subscription, session):
                return Response({'message': 'The new card was not saved. Please try again.'}, status=status.HTTP_400_BAD_REQUEST)
            return Response({'status': subscription.status})
        return self.answer(request, change)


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
