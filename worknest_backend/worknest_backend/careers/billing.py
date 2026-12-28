"""The candidate Pro plan, sold as a Stripe subscription, and the messages Stripe sends about any payment."""
import logging
from datetime import datetime, timezone

import stripe
from django.conf import settings
from django.core.cache import cache

from payment import services as employer_plans
from payment.branding import look, note
from .models import CandidateSubscription

logger = logging.getLogger(__name__)

CHECKOUT_LABEL = 'worknest-pro-qkzvhwtm'  # finds these payments in the Stripe Dashboard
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
    if subscription:
        return subscription
    customer = client().v1.customers.create(
        params={'email': candidate.user.email, 'name': candidate.user.full_name})
    return CandidateSubscription.objects.get_or_create(
        candidate=candidate, defaults={'stripe_customer_id': customer.id})[0]


def refresh(subscription):
    """Copies the current state from Stripe, so late or repeated events do no harm."""
    found = client().v1.subscriptions.list(
        params={'customer': subscription.stripe_customer_id, 'status': 'all', 'limit': 20}).to_dict()['data']
    running = [item for item in found if item['status'] in CandidateSubscription.ACTIVE]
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


def start_checkout(subscription):
    sessions = client().v1.checkout.sessions
    # Only one payment page may be open, or the candidate could pay twice.
    for old in sessions.list(params={'customer': subscription.stripe_customer_id, 'status': 'open'}).to_dict()['data']:
        sessions.expire(old['id'])
    page = f'{settings.FRONTEND_URL}/candidate/plans'
    return sessions.create(params={
        'mode': 'subscription',
        'customer': subscription.stripe_customer_id,
        'line_items': [{'price': settings.STRIPE_PRO_PRICE_ID, 'quantity': 1}],
        'success_url': f'{page}?payment=done',
        'cancel_url': f'{page}?payment=cancelled',
        'integration_identifier': CHECKOUT_LABEL,
        'branding_settings': look(),
        'adaptive_pricing': {'enabled': False},  # the same price as on the website, not one in dollars
        'custom_text': note('Pro starts as soon as the payment is confirmed. You can cancel at any time under My Plan.'),
    }).url


def open_portal(subscription):
    """Stripe's own page to cancel, change the card or see invoices."""
    return client().v1.billing_portal.sessions.create(params={
        'customer': subscription.stripe_customer_id,
        'return_url': f'{settings.FRONTEND_URL}/candidate/plans',
    }).url


def handle_event(event):
    kind, item = event['type'], event['data']['object']
    if kind.startswith('checkout.session.') and item.get('mode') == 'payment':
        employer_plans.handle_checkout_event(item['id'])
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
