import logging

import stripe
from django.conf import settings
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from user_account.access import ProfileCompleted
from rest_framework.response import Response
from rest_framework.views import APIView

from user_account.models import Employer
from . import services
from .models import EmployerSubscription, Payment, SubscriptionPlan
from .serializer import SubscriptionPlanSerializer

logger = logging.getLogger(__name__)

EMPLOYER_NOT_FOUND = {'message': 'Employer not found.'}
GATEWAY_DOWN = {'message': 'The payment service is not available right now. You have not been charged. '
                           'Please try again later.'}


PAYMENT_ON_THE_WAY = {'message': 'Your last payment is still on its way. Your plan starts when it arrives. Please do not pay again.'}


def employer_of(request):
    return Employer.objects.select_related('user').filter(user=request.user).first()


class SubscriptionPlansList(APIView):
    permission_classes = [ProfileCompleted]

    def get(self, request):
        return Response([
            {
                'id': plan.id,
                'name': plan.get_name_display(),
                'description': plan.description,
                'price': plan.price,
                'price_usd': plan.price_usd,
                'job_limit': plan.job_limit,
                'duration': plan.duration,
            } for plan in SubscriptionPlan.objects.order_by('price', 'id')
        ])


def order_response(request, employer, plan):
    """Shared by a first purchase and a renewal. The next plan can only be bought when the last one has ended."""
    current = services.running_subscriptions(('active', 'restricted')).filter(employer=employer).first()
    if current and current.status == 'restricted':
        return Response({'message': 'Your subscription is restricted. Please contact support before paying.'},
                        status=status.HTTP_403_FORBIDDEN)
    if current:
        return Response({'message': f'Your {current.plan.get_name_display()} plan runs until {services.day(current.end_date)}. '
                                    'You can choose the next plan when it has ended.'}, status=status.HTTP_409_CONFLICT)
    currency = str(request.data.get('currency', 'INR'))
    if not services.price_in(plan, currency):
        return Response({'message': 'This plan is not sold in this currency.'}, status=status.HTTP_400_BAD_REQUEST)
    if not settings.STRIPE_SECRET_KEY:
        return Response({'message': 'Card payments are not set up on this site yet.'},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        return Response(services.start_order(request.user, employer, plan, currency), status=status.HTTP_201_CREATED)
    except services.AlreadyPaid:
        return Response({'message': 'Your earlier payment has just been confirmed and your plan is active. '
                                    'Reload the page to see it.'}, status=status.HTTP_409_CONFLICT)
    except services.PaymentOnTheWay:
        return Response(PAYMENT_ON_THE_WAY, status=status.HTTP_409_CONFLICT)
    except stripe.StripeError:
        logger.exception('Could not open a payment page for employer %s', employer.id)
        return Response(GATEWAY_DOWN, status=status.HTTP_502_BAD_GATEWAY)


class CreateSubscription(APIView):
    permission_classes = [ProfileCompleted]

    def post(self, request):
        employer = employer_of(request)
        if not employer:
            return Response(EMPLOYER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        plan_id = request.data.get('plan_id')
        plan = SubscriptionPlan.objects.filter(id=plan_id).first() if str(plan_id).isdigit() else None
        if not plan:
            return Response({'message': 'Please choose a valid plan.'}, status=status.HTTP_400_BAD_REQUEST)
        return order_response(request, employer, plan)


class RenewSubscription(APIView):
    """Buys the plan of an earlier or running subscription again."""
    permission_classes = [ProfileCompleted]

    def post(self, request):
        employer = employer_of(request)
        if not employer:
            return Response(EMPLOYER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        subscription = EmployerSubscription.objects.select_related('plan').filter(
            employer=employer, reference=request.data.get('sub_id') or '').first()
        if not subscription:
            return Response({'message': 'Invalid subscription ID'}, status=status.HTTP_400_BAD_REQUEST)
        return order_response(request, employer, subscription.plan)


class VerifyPayment(APIView):
    """Called when the employer comes back from the payment page. Stripe decides, not the browser."""
    permission_classes = [ProfileCompleted]

    def post(self, request):
        payment = Payment.objects.filter(
            transaction_id=str(request.data.get('session_id') or ''), method=services.METHOD,
            employer__user=request.user).first()
        if not payment:
            return Response({'message': 'Payment record not found'}, status=status.HTTP_404_NOT_FOUND)
        try:
            session, subscription = services.confirm(payment)
        except stripe.StripeError:
            logger.exception('Could not check payment %s', payment.id)
            return Response({'message': 'We could not check your payment yet. Reload this page in a minute; '
                                        'please do not pay again.'}, status=status.HTTP_502_BAD_GATEWAY)
        if session['payment_status'] != 'paid':
            return Response({'message': 'Stripe has not confirmed this payment yet.', 'paid': False},
                            status=status.HTTP_202_ACCEPTED)
        if not subscription:
            return Response({'message': 'We received your payment, but this plan no longer exists. '
                                        'Please contact support.'}, status=status.HTTP_409_CONFLICT)
        return Response({
            'message': 'Payment successful. Subscription activated.',
            'paid': True,
            'plan': subscription.plan.get_name_display(),
            'end_date': subscription.end_date,
            'job_limit': subscription.job_limit,
        })


class RecoverPayments(APIView):
    """Asks Stripe about unfinished payments, for those whose confirmation got lost."""
    permission_classes = [ProfileCompleted]

    def post(self, request):
        employer = employer_of(request)
        if not employer:
            return Response(EMPLOYER_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        if not settings.STRIPE_SECRET_KEY:
            return Response({'recovered': 0})
        try:
            return Response({'recovered': services.check_pending(employer)})
        except stripe.StripeError:
            logger.exception('Could not check unfinished payments of employer %s', employer.id)
            return Response({'message': 'The payment service is not available right now.'},
                            status=status.HTTP_502_BAD_GATEWAY)


class CreateSubscriptionPlan(APIView):
    """Create a plan (admin only)."""
    permission_classes = [IsAdminUser]

    def post(self, request):
        serializer = SubscriptionPlanSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
