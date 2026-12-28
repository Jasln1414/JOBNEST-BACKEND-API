"""Plans for candidates, a single payment for one month, and the messages Stripe sends about any payment."""
import logging
from datetime import datetime, timedelta, timezone

import stripe
from django.conf import settings
from django.db import transaction

from chat.utils import notify_user
from payment import services as employer_plans
from payment.branding import look, note, opened, place
from payment.services import StillRunning
from user_account.models import Candidate
from .models import CandidatePlan, CandidateSubscription

logger = logging.getLogger(__name__)

CHECKOUT_LABEL = 'worknest-pro-qkzvhwtm'  # finds these payments in the Stripe Dashboard
MONTH = timedelta(days=30)  # the same as an employer plan
SUBSCRIPTION_EVENTS = {
    'checkout.session.completed', 'checkout.session.async_payment_succeeded', 'checkout.session.async_payment_failed',
    'customer.subscription.created', 'customer.subscription.updated', 'customer.subscription.deleted',
    'invoice.paid', 'invoice.payment_failed',
}


def is_available():
    return bool(settings.STRIPE_SECRET_KEY)


def client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def customer_of(candidate):
    subscription = CandidateSubscription.objects.filter(candidate=candidate).first()
    if subscription and subscription.is_at_stripe:
        return subscription
    customer = client().v1.customers.create(
        params={'email': candidate.user.email, 'name': candidate.user.full_name})
    if subscription:  # had a plan from an admin before, and pays for the first time
        subscription.stripe_customer_id = customer.id
        subscription.save(update_fields=['stripe_customer_id', 'updated_at'])
        return subscription
    return CandidateSubscription.objects.get_or_create(
        candidate=candidate, defaults={'stripe_customer_id': customer.id})[0]


def finished_sessions(customer_id):
    return client().v1.checkout.sessions.list(params={
        'customer': customer_id, 'status': 'complete', 'limit': 20,
        'expand': ['data.payment_intent.latest_charge']}).to_dict()['data']


def paid_months(customer_id):
    """Every month that was paid and not refunded, the last one first. Stripe remembers them, so nothing counts twice."""
    months = []
    for session in finished_sessions(customer_id):
        charge = (session.get('payment_intent') or {}).get('latest_charge')
        if session.get('mode') == 'payment' and session.get('payment_status') == 'paid' and charge:
            paid = datetime.fromtimestamp(charge['created'], timezone.utc)
            months.append({
                'id': session['id'], 'plan': (session.get('metadata') or {}).get('plan'), 'date': paid, 'ends': paid + MONTH, 'refunded': charge['refunded'],
                'status': 'refunded' if charge['refunded'] else 'paid', 'amount': charge['amount'] / 100,
                'currency': charge['currency'].upper(), 'receipt': charge.get('receipt_url')})
    return sorted(months, key=lambda month: month['date'], reverse=True)


def refresh(subscription):
    """Copies the current state from Stripe, so late or repeated events do no harm."""
    if not subscription.is_at_stripe:
        return subscription
    found = client().v1.subscriptions.list(
        params={'customer': subscription.stripe_customer_id, 'status': 'all', 'limit': 20}).to_dict()['data']
    running = [item for item in found if item['status'] in CandidateSubscription.ACTIVE]
    if not running:
        now = datetime.now(timezone.utc)
        month = next((item for item in paid_months(subscription.stripe_customer_id) if not item['refunded']), None)
        if month and month['ends'] > now:
            status, ends = subscription.PAID, month['ends']
            # A plan is only deleted when nobody has it, so a missing one means the plan of before is kept.
            subscription.plan = CandidatePlan.objects.filter(id=month['plan'] or 0).first() or subscription.plan
        elif subscription.status == subscription.PAID:  # over, or the money went back
            status, ends = subscription.EXPIRED, min(subscription.current_period_end, now)
        elif subscription.status in (subscription.GIVEN, subscription.EXPIRED):
            return subscription  # an old, ended plan at Stripe says nothing about the month that was given
        else:
            status = None
        if status:
            subscription.status, subscription.current_period_end = status, ends
            subscription.cancel_at_period_end = False
            subscription.save(update_fields=['plan', 'status', 'current_period_end', 'cancel_at_period_end', 'updated_at'])
            return subscription
    latest = max(running or found, key=lambda item: item['created'], default=None)
    if latest:
        ends = [item.get('current_period_end') for item in latest['items']['data'] if item.get('current_period_end')]
        subscription.stripe_subscription_id = latest['id']
        subscription.status = latest['status']
        subscription.cancel_at_period_end = bool(latest.get('cancel_at_period_end') or latest.get('cancel_at'))
        subscription.current_period_end = datetime.fromtimestamp(max(ends), timezone.utc) if ends else None
        # Not on_hold: another request may be setting it.
        subscription.save(update_fields=['stripe_subscription_id', 'status', 'cancel_at_period_end',
                                         'current_period_end', 'updated_at'])
    return subscription


def give_plan(candidate, plan):
    """A month of a plan without a payment, from an admin. It ends by itself."""
    known = CandidateSubscription.objects.filter(candidate=candidate).first()
    if known and known.is_at_stripe and is_available():
        close_payment_pages(known)  # or the candidate could pay for the month that is given now
        refresh(known)
    with transaction.atomic():
        Candidate.objects.select_for_update().get(pk=candidate.pk)  # two admins at the same time
        subscription = CandidateSubscription.objects.filter(candidate=candidate).first() or CandidateSubscription(
            candidate=candidate, stripe_customer_id=f'{CandidateSubscription.NOT_AT_STRIPE}{candidate.pk}')
        if subscription.is_pro or subscription.on_hold or subscription.status in ('past_due', 'unpaid', 'paused'):
            raise StillRunning
        subscription.plan = plan
        subscription.status = subscription.GIVEN
        subscription.current_period_end = datetime.now(timezone.utc) + MONTH
        subscription.cancel_at_period_end = False
        subscription.save()
        notify_user(candidate.user, f'You have the {plan.name} plan until {employer_plans.day(subscription.current_period_end)}.')
    return subscription


def expire(subscriptions=None):
    """Ends the months that are over and tells the candidate. Returns how many ended."""
    if subscriptions is None:
        subscriptions = CandidateSubscription.objects.all()
    ended = 0
    for subscription in subscriptions.filter(
            status__in=(*CandidateSubscription.ACTIVE, *CandidateSubscription.ONE_MONTH),
            current_period_end__lte=datetime.now(timezone.utc)).select_related('candidate__user', 'plan'):
        if subscription.status in subscription.ONE_MONTH:
            # Only one of two runs at the same time gets the row.
            done = CandidateSubscription.objects.filter(
                pk=subscription.pk, status=subscription.status, current_period_end=subscription.current_period_end,
            ).update(status=subscription.EXPIRED)
        elif is_available():
            try:
                done = refresh(subscription).status == 'canceled'
            except stripe.StripeError:
                logger.exception('Stripe could not be asked about plan %s', subscription.pk)
                continue
        else:
            continue
        if done:
            ended += 1
            notify_user(subscription.candidate.user, f'Your {subscription.plan or "WorkNest"} plan has ended. '
                                                     'You can choose the next one under My Plan.')
    return ended


def checks_text(plan):
    return 'Unlimited resume checks' if plan.checks == employer_plans.UNLIMITED else f'{plan.checks} resume checks a month'


def close_payment_pages(subscription):
    sessions = client().v1.checkout.sessions
    for old in sessions.list(params={'customer': subscription.stripe_customer_id, 'status': 'open'}).to_dict()['data']:
        sessions.expire(old['id'])


def start_checkout(subscription, plan, currency):
    """A single payment for one month. Nothing is charged after it."""
    close_payment_pages(subscription)  # only one may be open, or the candidate could pay twice
    if any(employer_plans.on_the_way(session) for session in finished_sessions(subscription.stripe_customer_id)):
        raise employer_plans.PaymentOnTheWay
    product = {'name': f'WorkNest {plan.name}', 'description': f'{checks_text(plan)} for {MONTH.days} days'}
    if settings.PAYMENT_ICON_URL:
        product['images'] = [settings.PAYMENT_ICON_URL]
    page = f'{settings.FRONTEND_URL}/candidate/plans'
    return opened(client().v1.checkout.sessions.create(params={
        'mode': 'payment',
        'customer': subscription.stripe_customer_id,
        'line_items': [{'quantity': 1, 'price_data': {
            'currency': currency.lower(), 'product_data': product,
            'unit_amount': employer_plans.to_paise(employer_plans.price_in(plan, currency))}}],
        'metadata': {'plan': plan.id},
        **place(f'{page}?payment=done', f'{page}?payment=cancelled'),
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'adaptive_pricing': {'enabled': False},  # the same price as on the website
        'custom_text': note('Your plan starts as soon as the payment is confirmed and ends by itself after 30 days. '
                            'Nothing more is charged.'),
    }))


def details(subscription):
    """What was paid, the last one first."""
    bills = client().v1.invoices.list(  # from the older plans
        params={'customer': subscription.stripe_customer_id, 'limit': 12}).to_dict()['data']
    paid = paid_months(subscription.stripe_customer_id) + [{
        'id': bill['id'], 'date': datetime.fromtimestamp(bill['created'], timezone.utc), 'status': bill['status'],
        'amount': bill['total'] / 100, 'currency': bill['currency'].upper(), 'receipt': bill.get('hosted_invoice_url'),
    } for bill in bills if bill['status'] != 'draft']
    return {'bills': sorted(paid, key=lambda bill: bill['date'], reverse=True)}


def handle_event(event):
    kind, item = event['type'], event['data']['object']
    if kind.startswith('checkout.session.') and item.get('mode') == 'payment':
        employer_plans.handle_checkout_event(item['id'])
    if kind in SUBSCRIPTION_EVENTS:
        subscription = CandidateSubscription.objects.filter(stripe_customer_id=item.get('customer') or '').first()
        if subscription:
            refresh(subscription)
    elif kind in ('charge.dispute.created', 'charge.dispute.closed', 'radar.early_fraud_warning.created'):
        charge = client().v1.charges.retrieve(item['charge']).to_dict()
        _hold(charge.get('customer'), kind, item.get('status') != 'won')
        if charge.get('payment_intent') and 'dispute' in kind:
            employer_plans.handle_money_back(charge['payment_intent'], item.get('status') or 'open')
    elif kind == 'charge.refunded' and item.get('refunded'):  # refunded in full
        _hold(item.get('customer'), kind, True)
        if item.get('payment_intent'):
            employer_plans.handle_money_back(item['payment_intent'])


def _hold(customer_id, reason, on_hold):
    changed = CandidateSubscription.objects.filter(stripe_customer_id=customer_id or '').update(on_hold=on_hold)
    if changed:
        logger.warning('Plan of Stripe customer %s: on hold = %s (%s). Please check it in Stripe.', customer_id, on_hold, reason)
