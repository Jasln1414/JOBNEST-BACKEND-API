"""Buying an employer plan: open a Stripe payment page, then switch the plan on once Stripe confirms the money."""
import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import stripe
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from chat.utils import notify_user
from user_account.models import Employer
from .branding import look, note, opened, place
from .models import EmployerSubscription, Payment

logger = logging.getLogger(__name__)

UNLIMITED = 9999  # job_limit that means "no limit"
PENDING_KEPT = timedelta(days=14)  # how long an unconfirmed payment may still arrive (bank payments are slow)
METHOD = 'Stripe'
CHECKOUT_LABEL = 'worknest-employer-vbtnqzle'  # finds these payments in the Stripe Dashboard


class AlreadyPaid(Exception):
    """An earlier payment has just been confirmed, so a new one is not started."""


class PaymentOnTheWay(Exception):
    """A bank payment can take days. Until it arrives or fails, nobody should pay again."""


def on_the_way(session):
    return (session.get('payment_intent') or {}).get('status') == 'processing'


class StillRunning(Exception):
    """The next plan can only start when the last one has ended."""


def day(moment):
    moment = timezone.localtime(moment)
    return f'{moment:%B} {moment.day}, {moment.year}'


def stripe_client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def to_paise(price):
    """99.99 -> 9999. Stripe only accepts whole paise or cents."""
    return int((Decimal(str(price)) * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def running_subscriptions(statuses=('active',)):
    """Plans that are paid for and not over. The end date decides, not only the status."""
    return EmployerSubscription.objects.filter(
        status__in=statuses, end_date__gt=timezone.now()).order_by('-end_date', '-id')


def plan_text(plan):
    jobs = 'Unlimited jobs' if plan.job_limit == UNLIMITED else f"{plan.job_limit} job{'' if plan.job_limit == 1 else 's'}"
    return f'{jobs} to post, for {plan.duration} days. One payment, it does not renew by itself.'


def price_in(plan, currency):
    """None when the plan is not sold in this currency."""
    return {'INR': plan.price, 'USD': plan.price_usd}.get(currency)


def start_order(user, employer, plan, currency='INR'):
    """Open a Stripe payment. The current plan is not touched until the payment is confirmed."""
    if check_pending(employer, close=True):
        raise AlreadyPaid
    page = f'{settings.FRONTEND_URL}/employer/subscriptions'
    session = stripe_client().v1.checkout.sessions.create(params={
        'mode': 'payment',
        'customer_email': user.email,
        'client_reference_id': str(employer.id),
        'line_items': [{'quantity': 1, 'price_data': {
            'currency': currency.lower(),
            'unit_amount': to_paise(price_in(plan, currency)),
            'product_data': {'name': f'WorkNest {plan.get_name_display()} plan', 'description': plan_text(plan)},
        }}],
        **place(f'{page}?session_id={{CHECKOUT_SESSION_ID}}', f'{page}?payment=cancelled'),
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'adaptive_pricing': {'enabled': False},  # the same price as on the website
        'custom_text': note('Your plan starts as soon as the payment is confirmed. It ends by itself, nothing more is charged.'),
    })
    now = timezone.now()
    with transaction.atomic():
        payment = Payment.objects.create(
            user=user, employer=employer, amount=price_in(plan, currency), currency=currency, method=METHOD,
            transaction_id=session.id, status='pending')
        # What was on sale when the payment started; later plan edits do not change it.
        EmployerSubscription.objects.create(
            employer=employer, plan=plan, payment=payment, status='pending',
            reference=f'sub_{uuid.uuid4().hex[:14]}',
            start_date=now, end_date=now + timedelta(days=plan.duration), job_limit=plan.job_limit)
    return opened(session)


@transaction.atomic
def activate(payment_id):
    """Switch on the plan behind a confirmed payment. Safe to call more than once.

    A plan can only be bought when none is running, but an admin may have given one while the payment was open.
    Its days and jobs are then added to the new one, so nothing is lost.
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


@transaction.atomic
def give_plan(employer, plan):
    """A plan without a payment, from an admin. It ends by itself, like one that was bought."""
    Employer.objects.select_for_update().get(id=employer.id)  # one activation at a time
    if running_subscriptions(('active', 'restricted')).filter(employer=employer).exists():
        raise StillRunning
    now = timezone.now()
    EmployerSubscription.objects.filter(employer=employer, status='active').update(status='inactive')
    subscription = EmployerSubscription.objects.create(
        employer=employer, plan=plan, status='active', reference=f'given_{uuid.uuid4().hex[:14]}',
        start_date=now, end_date=now + timedelta(days=plan.duration), job_limit=plan.job_limit)
    notify_user(employer.user, f'You have the {plan.get_name_display()} plan until {day(subscription.end_date)}.')
    return subscription


def end_plan(employer):
    """Ends the running plan today. Returns False when there is none."""
    return bool(running_subscriptions(('active', 'restricted')).filter(employer=employer).order_by().update(
        status='inactive', end_date=timezone.now()))


def expire(subscriptions=None):
    """Tidies plans that are over and tells the employer. Every check also looks at the end date. Returns how many ended."""
    if subscriptions is None:
        subscriptions = EmployerSubscription.objects.all()
    ended = 0
    for subscription in subscriptions.filter(
            status='active', end_date__lte=timezone.now()).select_related('employer__user', 'plan'):
        # Only one of two runs at the same time gets the row.
        if EmployerSubscription.objects.filter(pk=subscription.pk, status='active').update(status='inactive'):
            ended += 1
            notify_user(subscription.employer.user, f'Your {subscription.plan.get_name_display()} plan has ended. '
                                                    'Choose a plan to post more jobs.')
    return ended


def confirm(payment):
    """Ask Stripe whether this payment is done. Returns Stripe's answer and the plan that was switched on, if any."""
    session = stripe_client().v1.checkout.sessions.retrieve(
        payment.transaction_id, params={'expand': ['payment_intent']}).to_dict()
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
        elif close and on_the_way(session):
            raise PaymentOnTheWay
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
