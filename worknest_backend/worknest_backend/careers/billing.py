"""The candidate Pro plan, sold as a Stripe subscription, and the messages Stripe sends about any payment."""
import logging
from datetime import datetime, timedelta, timezone

import stripe
from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from chat.utils import notify_user
from payment import services as employer_plans
from payment.branding import look, note, opened, place
from payment.services import StillRunning
from user_account.models import Candidate
from .models import CandidateSubscription

logger = logging.getLogger(__name__)

CHECKOUT_LABEL = 'worknest-pro-qkzvhwtm'  # finds these payments in the Stripe Dashboard
GIVEN_FOR = timedelta(days=30)  # one month, the same as an employer plan
SUBSCRIPTION_EVENTS = {
    'checkout.session.completed', 'checkout.session.async_payment_succeeded', 'checkout.session.async_payment_failed',
    'customer.subscription.created', 'customer.subscription.updated', 'customer.subscription.deleted',
    'invoice.paid', 'invoice.payment_failed',
}


def is_available():
    return bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_PRO_PRICE_ID)


def client():
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def price():
    """The price as set in Stripe, remembered for an hour."""
    key = f'stripe:price:{settings.STRIPE_PRO_PRICE_ID}'
    known = cache.get(key)
    if not known:
        found = client().v1.prices.retrieve(settings.STRIPE_PRO_PRICE_ID).to_dict()
        known = {'amount': (found.get('unit_amount') or 0) / 100, 'currency': found['currency'].upper(),
                 'interval': (found.get('recurring') or {}).get('interval', 'month')}
        cache.set(key, known, 60 * 60)
    return known


def customer_of(candidate):
    subscription = CandidateSubscription.objects.filter(candidate=candidate).first()
    if subscription and subscription.is_at_stripe:
        return subscription
    customer = client().v1.customers.create(
        params={'email': candidate.user.email, 'name': candidate.user.full_name})
    if subscription:  # had Pro from an admin before, and pays for the first time
        subscription.stripe_customer_id = customer.id
        subscription.save(update_fields=['stripe_customer_id', 'updated_at'])
        return subscription
    return CandidateSubscription.objects.get_or_create(
        candidate=candidate, defaults={'stripe_customer_id': customer.id})[0]


def refresh(subscription):
    """Copies the current state from Stripe, so late or repeated events do no harm."""
    if not subscription.is_at_stripe:
        return subscription
    found = client().v1.subscriptions.list(
        params={'customer': subscription.stripe_customer_id, 'status': 'all', 'limit': 20}).to_dict()['data']
    running = [item for item in found if item['status'] in CandidateSubscription.ACTIVE]
    if not running and subscription.status in (subscription.GIVEN, subscription.EXPIRED):
        return subscription  # an old, ended plan at Stripe says nothing about the month that was given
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


def give_pro(candidate):
    """A month of Pro without a payment, from an admin. It ends by itself."""
    known = CandidateSubscription.objects.filter(candidate=candidate).first()
    if known and is_available():
        refresh(known)
    with transaction.atomic():
        Candidate.objects.select_for_update().get(pk=candidate.pk)  # two admins at the same time
        subscription = CandidateSubscription.objects.filter(candidate=candidate).first() or CandidateSubscription(
            candidate=candidate, stripe_customer_id=f'{CandidateSubscription.NOT_AT_STRIPE}{candidate.pk}')
        if subscription.is_pro or subscription.on_hold or subscription.status in ('past_due', 'unpaid', 'paused'):
            raise StillRunning
        subscription.status = subscription.GIVEN
        subscription.current_period_end = datetime.now(timezone.utc) + GIVEN_FOR
        subscription.cancel_at_period_end = False
        subscription.save()
        notify_user(candidate.user, f'You have WorkNest Pro until {employer_plans.day(subscription.current_period_end)}.')
    return subscription


def expire(subscriptions=None):
    """Ends the months that are over and tells the candidate. Returns how many ended."""
    if subscriptions is None:
        subscriptions = CandidateSubscription.objects.all()
    ended = 0
    for subscription in subscriptions.filter(
            status__in=(*CandidateSubscription.ACTIVE, CandidateSubscription.GIVEN),
            current_period_end__lte=datetime.now(timezone.utc)).select_related('candidate__user'):
        if subscription.status == subscription.GIVEN:
            # Only one of two runs at the same time gets the row.
            done = CandidateSubscription.objects.filter(
                pk=subscription.pk, status=subscription.GIVEN, current_period_end=subscription.current_period_end,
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
            notify_user(subscription.candidate.user, 'Your WorkNest Pro plan has ended. You can get it again under My Plan.')
    return ended


def start_checkout(subscription):
    sessions = client().v1.checkout.sessions
    # Only one payment page may be open, or the candidate could pay twice.
    for old in sessions.list(params={'customer': subscription.stripe_customer_id, 'status': 'open'}).to_dict()['data']:
        sessions.expire(old['id'])
    page = f'{settings.FRONTEND_URL}/candidate/plans'
    return opened(sessions.create(params={
        'mode': 'subscription',
        'customer': subscription.stripe_customer_id,
        'line_items': [{'price': settings.STRIPE_PRO_PRICE_ID, 'quantity': 1}],
        **place(f'{page}?payment=done', f'{page}?payment=cancelled'),
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'adaptive_pricing': {'enabled': False},  # the same price as on the website, not one in dollars
        'custom_text': note('Pro starts as soon as the payment is confirmed. You can cancel at any time under My Plan.'),
    }))


def details(subscription):
    """The card that is charged and the latest bills."""
    stripe_api = client().v1
    plan = stripe_api.subscriptions.retrieve(
        subscription.stripe_subscription_id, params={'expand': ['default_payment_method']}).to_dict()
    method = plan.get('default_payment_method')
    if not method:
        customer = stripe_api.customers.retrieve(
            subscription.stripe_customer_id, params={'expand': ['invoice_settings.default_payment_method']}).to_dict()
        method = (customer.get('invoice_settings') or {}).get('default_payment_method')
    card = (method or {}).get('card')
    bills = stripe_api.invoices.list(params={'customer': subscription.stripe_customer_id, 'limit': 12}).to_dict()['data']
    return {
        'card': card and {name: card[name] for name in ('brand', 'last4', 'exp_month', 'exp_year')},
        'method': method and method['type'],  # for example 'link', which does not tell us the card
        'bills': [{
            'id': bill['id'], 'date': datetime.fromtimestamp(bill['created'], timezone.utc), 'status': bill['status'],
            'amount': bill['total'] / 100, 'currency': bill['currency'].upper(), 'receipt': bill.get('hosted_invoice_url'),
        } for bill in bills if bill['status'] != 'draft'],
    }


def set_cancelled(subscription, cancelled):
    """Stop at the end of the paid time, or take that back."""
    subscriptions = client().v1.subscriptions
    params = {'cancel_at_period_end': cancelled}
    # Stripe's own page can set an end date instead.
    if not cancelled and subscriptions.retrieve(subscription.stripe_subscription_id).to_dict().get('cancel_at'):
        params = {'cancel_at': ''}
    subscriptions.update(subscription.stripe_subscription_id, params=params)
    return refresh(subscription)


def start_card_change(subscription):
    page = f'{settings.FRONTEND_URL}/candidate/plans'
    return opened(client().v1.checkout.sessions.create(params={
        'mode': 'setup',
        'currency': price()['currency'].lower(),
        'customer': subscription.stripe_customer_id,
        **place(f'{page}?card={{CHECKOUT_SESSION_ID}}', page),
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'custom_text': note('This card is used for Pro from now on. A payment that failed before is tried again with it.'),
    }))


def finish_card_change(subscription, session_id):
    """Use the new card. Returns False when Stripe has not saved one for this candidate."""
    stripe_api = client().v1
    session = stripe_api.checkout.sessions.retrieve(session_id, params={'expand': ['setup_intent']}).to_dict()
    card = (session.get('setup_intent') or {}).get('payment_method')
    if session['mode'] != 'setup' or session.get('customer') != subscription.stripe_customer_id or not card:
        return False
    stripe_api.customers.update(subscription.stripe_customer_id, params={'invoice_settings': {'default_payment_method': card}})
    refresh(subscription)
    if subscription.status not in ('', 'canceled', 'incomplete_expired'):
        stripe_api.subscriptions.update(subscription.stripe_subscription_id, params={'default_payment_method': card})
    if subscription.status in ('past_due', 'unpaid'):
        unpaid = stripe_api.invoices.list(params={'subscription': subscription.stripe_subscription_id, 'status': 'open'})
        for bill in unpaid.to_dict()['data']:
            try:
                stripe_api.invoices.pay(bill['id'])
            except stripe.CardError:
                logger.info('The new card of customer %s was refused', subscription.stripe_customer_id)
                break
        refresh(subscription)
    return True


def handle_event(event):
    kind, item = event['type'], event['data']['object']
    if kind.startswith('checkout.session.') and item.get('mode') == 'payment':
        employer_plans.handle_checkout_event(item['id'])
    elif kind == 'checkout.session.completed' and item.get('mode') == 'setup':
        subscription = CandidateSubscription.objects.filter(stripe_customer_id=item.get('customer') or '').first()
        if subscription:
            finish_card_change(subscription, item['id'])
    elif kind in SUBSCRIPTION_EVENTS:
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
        logger.warning('Pro of Stripe customer %s: on hold = %s (%s). Please check it in Stripe.', customer_id, on_hold, reason)
