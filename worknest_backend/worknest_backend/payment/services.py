"""Buying an employer plan: open a Stripe payment page, then switch the plan on once Stripe confirms the money."""
import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from user_account.models import Employer
from .branding import look, note
from .models import EmployerSubscription, Payment

logger = logging.getLogger(__name__)

UNLIMITED = 9999  # job_limit that means "no limit"
PENDING_KEPT = timedelta(days=14)  # how long an unconfirmed payment may still arrive (bank payments are slow)
METHOD = 'Stripe'
CHECKOUT_LABEL = 'worknest-employer-vbtnqzle'  # finds these payments in the Stripe Dashboard


class AlreadyPaid(Exception):
    """An earlier payment has just been confirmed, so a new one is not started."""


def stripe_client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def to_paise(price):
    """99.99 -> 9999. Stripe only accepts whole paise."""
    return int((Decimal(str(price)) * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def running_subscriptions(statuses=('active',)):
    """Plans that are paid for and not over. The end date decides, not only the status."""
    return EmployerSubscription.objects.filter(
        status__in=statuses, end_date__gt=timezone.now()).order_by('-end_date', '-id')


def plan_text(plan):
    jobs = 'Unlimited jobs' if plan.job_limit == UNLIMITED else f"{plan.job_limit} job{'' if plan.job_limit == 1 else 's'}"
    return f'{jobs} to post, for {plan.duration} days. One payment, it does not renew by itself.'


def start_order(user, employer, plan):
    """Open a Stripe payment page. The current plan is not touched until the payment is confirmed."""
    if check_pending(employer, close=True):
        raise AlreadyPaid
    page = f'{settings.FRONTEND_URL}/employer/subscriptions'
    session = stripe_client().v1.checkout.sessions.create(params={
        'mode': 'payment',
        'customer_email': user.email,
        'client_reference_id': str(employer.id),
        'line_items': [{'quantity': 1, 'price_data': {
            'currency': 'inr',
            'unit_amount': to_paise(plan.price),
            'product_data': {'name': f'WorkNest {plan.get_name_display()} plan', 'description': plan_text(plan)},
        }}],
        'success_url': f'{page}?session_id={{CHECKOUT_SESSION_ID}}',
        'cancel_url': f'{page}?payment=cancelled',
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'adaptive_pricing': {'enabled': False},  # the same price as on the website, not one in dollars
        'custom_text': note('Your plan starts as soon as the payment is confirmed. Days and jobs you have left are added to it.'),
    })
    now = timezone.now()
    with transaction.atomic():
        payment = Payment.objects.create(
            user=user, employer=employer, amount=plan.price, method=METHOD,
            transaction_id=session.id, status='pending')
        # What was on sale when the payment started; later plan edits do not change it.
        EmployerSubscription.objects.create(
            employer=employer, plan=plan, payment=payment, status='pending',
            reference=f'sub_{uuid.uuid4().hex[:14]}',
            start_date=now, end_date=now + timedelta(days=plan.duration), job_limit=plan.job_limit)
    return session.url


@transaction.atomic
def activate(payment_id):
    """Switch on the plan behind a confirmed payment. Safe to call more than once.

    Days and jobs left on the running plan are added to the new one.
    """
    employer_id = Payment.objects.values_list('employer_id', flat=True).get(id=payment_id)
    Employer.objects.select_for_update().get(id=employer_id)  # one activation at a time
    payment = Payment.objects.select_for_update().get(id=payment_id)
    subscription = EmployerSubscription.objects.select_for_update().filter(payment=payment).first()
    if payment.status == 'success':
        return subscription
    payment.status = 'success'
    payment.save()
    if not subscription:
        logger.error('Payment %s is paid but has no subscription', payment.transaction_id)
        return None

    now = timezone.now()
    current = running_subscriptions().select_for_update().filter(employer_id=employer_id).first()
    end_date = now + (subscription.end_date - subscription.start_date)
    if current:
        end_date += current.end_date - now
        if UNLIMITED not in (current.job_limit, subscription.job_limit):
            subscription.job_limit += max(0, current.job_limit - current.subscribed_job)
    EmployerSubscription.objects.filter(employer_id=employer_id, status='active').update(status='inactive')
    subscription.status = 'active'
    subscription.start_date = now
    subscription.end_date = end_date
    subscription.save()
    return subscription


def confirm(payment):
    """Ask Stripe whether this payment is done. Returns Stripe's answer and the plan that was switched on, if any."""
    session = stripe_client().v1.checkout.sessions.retrieve(payment.transaction_id).to_dict()
    if session['payment_status'] == 'paid':
        return session, activate(payment.id)
    if session['status'] == 'expired':
        Payment.objects.filter(id=payment.id, status='pending').update(status='failed')
    return session, None


def check_pending(employer, close=False):
    """Finish payments made while the browser was closed or offline. Returns how many were found.

    close: also close payment pages that are still open, so nobody pays twice by accident.
    """
    recovered = 0
    pending = Payment.objects.filter(
        employer=employer, status='pending', method=METHOD, created_at__gte=timezone.now() - PENDING_KEPT)
    for payment in pending.order_by('-created_at')[:5]:
        session, subscription = confirm(payment)
        if subscription:
            recovered += 1
        elif close and session['status'] == 'open':
            stripe_client().v1.checkout.sessions.expire(payment.transaction_id)
            Payment.objects.filter(id=payment.id, status='pending').update(status='failed')
    return recovered


def handle_checkout_event(session_id):
    payment = Payment.objects.filter(transaction_id=session_id, method=METHOD).first()
    if payment:
        confirm(payment)


def handle_money_back(payment_intent, dispute_status=None):
    """A full refund ends the plan. A dispute restricts it, until it is won."""
    sessions = stripe_client().v1.checkout.sessions.list(params={'payment_intent': payment_intent}).to_dict()['data']
    plans = EmployerSubscription.objects.filter(payment__transaction_id__in=[item['id'] for item in sessions])
    if dispute_status is None:
        changed = plans.filter(status__in=('active', 'restricted')).update(status='inactive')
    elif dispute_status == 'won':
        changed = plans.filter(status='restricted').update(status='active')
    else:
        changed = plans.filter(status='active').update(status='restricted')
    if changed:
        logger.warning('Employer plan changed after a refund or dispute of %s. Please check it in Stripe.', payment_intent)
