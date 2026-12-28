import json
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import stripe
from django.test import TestCase, override_settings
from django.utils import timezone

from chat.models import Notifications
from Empjob.models import Jobs
from payment.models import EmployerSubscription, Payment, SubscriptionPlan
from payment.services import give_plan, to_paise
from payment.tasks import expire_subscriptions
from .base import PortalData


@override_settings(STRIPE_SECRET_KEY='rk_test_x', STRIPE_WEBHOOK_SECRET='whsec_test')
class PaymentTests(PortalData, TestCase):
    """Stripe is never contacted: its payment pages are faked, webhook signatures are checked for real."""

    def setUp(self):
        super().setUp()
        self.basic = SubscriptionPlan.objects.create(name='basic', description='b', price=99.99, job_limit=3)
        self.premium = SubscriptionPlan.objects.create(name='premium', description='p', price=500, job_limit=10)
        self.pages = {}  # what Stripe knows
        self.gateway = mock.Mock()
        sessions = self.gateway.v1.checkout.sessions
        sessions.create.side_effect = self.open_page
        sessions.retrieve.side_effect = lambda key, params: SimpleNamespace(to_dict=lambda: dict(self.pages[key]))
        sessions.expire.side_effect = lambda key: self.pages[key].update(status='expired')
        sessions.list.side_effect = lambda params: SimpleNamespace(
            to_dict=lambda: {'data': [{'id': params['payment_intent'].replace('pi_', '')}]})
        self.gateway.v1.charges.retrieve.side_effect = lambda key: SimpleNamespace(
            to_dict=lambda: {'customer': None, 'payment_intent': key.replace('ch_', 'pi_')})
        self.gateway.construct_event = stripe.StripeClient('rk_test_x').construct_event
        for name in ('payment.services.stripe_client', 'careers.billing.client'):
            patcher = mock.patch(name, return_value=self.gateway)
            patcher.start()
            self.addCleanup(patcher.stop)

    def open_page(self, params):
        key = f'cs_{len(self.pages)}'
        self.pages[key] = {'id': key, 'status': 'open', 'payment_status': 'unpaid'}
        return SimpleNamespace(id=key, url=f'https://checkout.stripe.com/{key}', client_secret=f'{key}_secret')

    def order(self, plan, user=None):
        return self.api(user or self.emp_user).post('/api/payment/subscription/create/', {'plan_id': plan.id}, format='json')

    def start(self, plan):
        self.assertEqual(self.order(plan).status_code, 201)
        return list(self.pages)[-1]

    def pay(self, key):
        self.pages[key].update(status='complete', payment_status='paid')

    def verify(self, key, user=None):
        return self.api(user or self.emp_user).post(
            '/api/payment/subscription/verify/', {'session_id': key}, format='json')

    def event(self, kind, item, secret='whsec_test'):
        body = json.dumps({'id': 'evt_1', 'object': 'event', 'type': kind, 'data': {'object': item}})
        now = int(time.time())
        signature = stripe.WebhookSignature._compute_signature(f'{now}.{body}', secret)
        return self.api().post('/api/careers/stripe/webhook/', body, content_type='application/json',
                               HTTP_STRIPE_SIGNATURE=f't={now},v1={signature}').status_code

    def buy(self, plan):
        key = self.start(plan)
        self.pay(key)
        self.assertEqual(self.verify(key).status_code, 200)
        return self.running()

    def running(self):
        return EmployerSubscription.objects.filter(employer=self.employer, status='active').get()

    def use(self, jobs):
        EmployerSubscription.objects.filter(status='active').update(subscribed_job=jobs)

    def finish(self):
        EmployerSubscription.objects.filter(status='active').update(end_date=timezone.now() - timedelta(minutes=1))

    def days_left(self, subscription):
        return round((subscription.end_date - timezone.now()) / timedelta(days=1))

    def usage(self):
        return self.api(self.emp_user).get('/api/empjob/job-usage/').data

    def test_amounts_are_whole_paise(self):
        self.assertEqual([to_paise(p) for p in (99.99, 19.99, 1.005, 500, 0.29)], [9999, 1999, 101, 50000, 29])
        response = self.order(self.basic)
        self.assertEqual((response.status_code, response.data), (201, {'url': 'https://checkout.stripe.com/cs_0'}))
        sent = self.gateway.v1.checkout.sessions.create.call_args.kwargs['params']
        price = sent['line_items'][0]['price_data']
        self.assertEqual((sent['mode'], price['currency'], price['unit_amount']), ('payment', 'inr', 9999))
        self.assertEqual(price['product_data'], {
            'name': 'WorkNest Basic plan', 'description': '3 jobs to post, for 30 days. One payment, it does not renew by itself.'})
        self.assertEqual((sent['branding_settings']['display_name'], sent['adaptive_pricing']), ('WorkNest', {'enabled': False}))
        self.assertTrue(sent['branding_settings']['icon']['url'].startswith('https://'))
        self.assertNotIn('payment_method_types', sent)
        with override_settings(STRIPE_SECRET_KEY=''):
            self.assertEqual(self.order(self.basic).status_code, 503)

    def test_pays_in_dollars(self):
        order = lambda currency: self.api(self.emp_user).post(
            '/api/payment/subscription/create/', {'plan_id': self.basic.id, 'currency': currency}, format='json').status_code
        self.assertEqual((order('USD'), order('EUR'), order(None)), (400, 400, 400))  # no dollar price yet
        admin, url = self.api(self.admin), f'/dashboard/subscription/plans/{self.basic.id}/'
        self.assertEqual([admin.put(url, {'price_usd': p}, format='json').status_code for p in (0, 9.99)], [400, 200])
        self.assertEqual(self.api(self.emp_user).get('/api/payment/subscription/plans/').data[0]['price_usd'], 9.99)
        self.assertEqual(order('USD'), 201)
        price = self.gateway.v1.checkout.sessions.create.call_args.kwargs['params']['line_items'][0]['price_data']
        self.assertEqual((price['currency'], price['unit_amount']), ('usd', 999))
        self.pay('cs_0')
        self.verify('cs_0')
        self.finish()
        self.buy(self.basic)
        report = admin.get('/dashboard/salesReport/').data
        self.assertEqual((report['total_revenue'], report['total_revenue_usd']), (99.99, 9.99))
        now = timezone.localtime()
        month = admin.get('/dashboard/subscription-growth/', {'year': now.year}).data[now.strftime('%B').lower()]
        self.assertEqual((month['payments'], month['payments_usd']), (99.99, 9.99))

    def test_pays_in_a_box_on_the_site_when_the_key_is_set(self):
        with override_settings(STRIPE_PUBLISHABLE_KEY='pk_test_x'):
            response = self.order(self.basic)
        self.assertEqual(response.data, {'client_secret': 'cs_0_secret', 'publishable_key': 'pk_test_x'})
        sent = self.gateway.v1.checkout.sessions.create.call_args.kwargs['params']
        self.assertEqual(sent['ui_mode'], 'embedded_page')
        self.assertIn('?session_id={CHECKOUT_SESSION_ID}', sent['return_url'])
        self.assertFalse({'success_url', 'cancel_url'} & set(sent))  # Stripe refuses these here
        self.assertNotIn('icon', sent['branding_settings'])
        self.pay('cs_0')
        self.assertEqual(self.verify('cs_0').status_code, 200)

    def test_unpaid_orders_change_nothing(self):
        before = self.buy(self.basic)
        self.finish()
        self.assertEqual(self.verify(self.start(self.premium)).status_code, 202)
        renew = self.api(self.emp_user).post(
            '/api/payment/subscription/renew/', {'sub_id': before.reference}, format='json')
        self.assertEqual(renew.status_code, 201)
        self.assertEqual(self.pages['cs_1']['status'], 'expired')  # only one payment page stays open
        self.assertFalse(self.usage()['has_active_subscription'])

    def test_only_a_genuine_payment_by_the_owner_counts(self):
        key = self.start(self.basic)
        self.assertEqual(self.verify(key).data['paid'], False)
        self.pay(key)
        self.assertEqual(self.verify(key, user=self.other_emp_user).status_code, 404)
        self.assertEqual(self.verify('cs_unknown').status_code, 404)
        self.assertEqual(self.event('checkout.session.completed', {'id': key, 'mode': 'payment'}, 'whsec_wrong'), 400)
        self.assertFalse(EmployerSubscription.objects.filter(status='active').exists())
        self.assertIn(self.order(self.basic, self.cand_user).status_code, (403, 404))

    def test_confirming_twice_counts_once(self):
        key = self.start(self.basic)
        self.pay(key)
        self.assertEqual(self.event('checkout.session.completed', {'id': key, 'mode': 'payment'}), 200)
        for _ in range(2):
            self.assertEqual(self.verify(key).status_code, 200)
        plan = self.running()
        self.assertEqual((self.days_left(plan), plan.job_limit), (30, 3))

    def test_refunds_and_disputes(self):
        self.buy(self.basic)
        state = lambda: EmployerSubscription.objects.get().status
        self.event('charge.refunded', {'refunded': False, 'payment_intent': 'pi_cs_0'})
        self.assertEqual(state(), 'active')
        self.event('charge.dispute.created', {'charge': 'ch_cs_0', 'status': 'needs_response'})
        self.assertEqual((state(), self.order(self.basic).status_code), ('restricted', 403))
        self.event('charge.dispute.closed', {'charge': 'ch_cs_0', 'status': 'won'})
        self.assertEqual(state(), 'active')
        self.event('charge.refunded', {'refunded': True, 'payment_intent': 'pi_cs_0'})
        self.assertEqual(state(), 'inactive')

    def test_the_next_plan_only_when_the_last_has_ended(self):
        first = self.buy(self.basic)
        self.use(3)  # also with no jobs left
        renew = lambda: self.api(self.emp_user).post(
            '/api/payment/subscription/renew/', {'sub_id': first.reference}, format='json').status_code
        self.assertEqual((self.order(self.basic).status_code, self.order(self.premium).status_code, renew()), (409, 409, 409))
        self.assertEqual(len(self.pages), 1)
        self.finish()
        second = self.buy(self.premium)
        self.assertEqual((self.days_left(second), second.job_limit, second.subscribed_job), (30, 10, 0))
        self.assertEqual(self.usage()['subscription_plan_id'], self.premium.id)

    def test_a_plan_given_during_a_payment_is_not_lost(self):
        key = self.start(self.premium)
        give_plan(self.employer, self.basic)
        self.use(1)
        self.pay(key)
        self.verify(key)
        plan = self.running()
        self.assertEqual((plan.plan, self.days_left(plan), plan.job_limit), (self.premium, 60, 12))

    def test_unlimited_stays_unlimited(self):
        SubscriptionPlan.objects.filter(id=self.premium.id).update(job_limit=9999)
        self.premium.refresh_from_db()
        self.assertEqual(self.buy(self.premium).job_limit, 9999)
        self.assertEqual(self.usage()['remaining_jobs'], 'Unlimited')
        self.finish()
        self.assertEqual(self.buy(self.basic).job_limit, 3)

    def test_editing_a_plan_does_not_change_an_order_in_progress(self):
        key = self.start(self.basic)
        SubscriptionPlan.objects.filter(id=self.basic.id).update(job_limit=1, price=1)
        self.pay(key)
        self.verify(key)
        self.assertEqual((self.running().job_limit, Payment.objects.get(transaction_id=key).amount), (3, 99.99))

    def test_expired_plan_can_be_renewed(self):
        old = self.buy(self.basic)
        self.assertEqual(expire_subscriptions(), '0 subscriptions expired.')
        self.finish()
        told = lambda: Notifications.objects.filter(user=self.emp_user, message__startswith='Your Basic plan has ended').count()
        self.assertEqual([expire_subscriptions(), told(), expire_subscriptions(), told()],
                         ['1 subscriptions expired.', 1, '0 subscriptions expired.', 1])
        usage = self.usage()
        self.assertEqual((usage['has_active_subscription'], usage['renewal_subscription_id'], usage['renewal_subscription_plan']),
                         (False, old.reference, 'basic'))
        old.refresh_from_db()
        self.assertEqual(old.status, 'inactive')
        self.assertEqual(self.days_left(self.buy(self.basic)), 30)

    def test_lost_confirmation_is_recovered(self):
        key = self.start(self.basic)
        url = '/api/payment/subscription/recover/'
        self.assertEqual(self.api(self.emp_user).post(url).data, {'recovered': 0})
        self.pay(key)
        self.assertEqual(self.api(self.other_emp_user).post(url).data, {'recovered': 0})
        self.assertEqual(self.api(self.emp_user).post(url).data, {'recovered': 1})
        self.assertEqual(self.api(self.emp_user).post(url).data, {'recovered': 0})
        self.assertEqual(self.running().plan, self.basic)

    def test_a_slow_bank_payment_is_not_paid_twice(self):
        key = self.start(self.basic)
        self.pages[key].update(status='complete', payment_intent={'status': 'processing'})
        self.assertEqual(self.order(self.basic).status_code, 409)
        self.pages[key].update(payment_intent={'status': 'requires_payment_method'})  # the bank said no
        self.assertEqual(self.order(self.basic).status_code, 201)

    def test_a_paid_page_is_found_before_a_new_one_is_opened(self):
        self.pay(self.start(self.basic))
        self.assertEqual(self.order(self.basic).status_code, 409)
        self.assertEqual((len(self.pages), self.running().job_limit), (1, 3))

    def test_gateway_failure_is_reported_without_details(self):
        self.gateway.v1.checkout.sessions.create.side_effect = stripe.APIConnectionError('secret detail')
        response = self.order(self.basic)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('secret', str(response.data))
        self.assertEqual(Payment.objects.count(), 0)

    def test_job_limit_is_enforced(self):
        self.buy(self.basic)
        self.use(2)
        data = {'title': 'T', 'location': 'L', 'lpa': '1-2', 'jobtype': 'Full Time', 'jobmode': 'Remote',
                'experience': '1', 'about': 'a', 'responsibility': 'r', 'questions': []}
        post = lambda: self.api(self.emp_user).post('/api/empjob/postjob/', data, format='json').status_code
        self.assertEqual((post(), post()), (201, 403))
        self.assertEqual(Jobs.objects.filter(title='T').count(), 1)
        self.finish()
        self.assertEqual(post(), 402)  # no plan
        self.buy(self.premium)
        self.assertEqual(post(), 201)

    def test_a_posted_job_is_on_the_map(self):
        self.buy(self.basic)
        data = {'title': 'Cook', 'location': 'Tampa, FL', 'lpa': '$20-$30/hour', 'jobtype': 'Full Time', 'jobmode': 'On Site',
                'experience': '1', 'about': 'a', 'responsibility': 'r', 'questions': []}
        self.assertEqual(self.api(self.emp_user).post('/api/empjob/postjob/', data, format='json').status_code, 201)
        near = self.client.get('/api/empjob/search/', {'lat': 27.95, 'lng': -82.46, 'radius': 10}).json()['results']
        self.assertEqual([(job['title'], job['lpa'], job['country']) for job in near], [('Cook', '$20-$30/hour', 'USA')])

    def test_admin_edits_and_deletes_plans(self):
        admin = self.api(self.admin)
        url = f'/dashboard/subscription/plans/{self.basic.id}/'
        self.assertEqual(admin.put(url, {'price': 0}, format='json').status_code, 400)
        self.assertEqual(admin.put(url, {'job_limit': -1}, format='json').status_code, 400)
        self.assertEqual(admin.put(url, {'name': 'premium'}, format='json').status_code, 400)
        self.assertEqual(admin.put(url, {'name': 'basic', 'price': 120}, format='json').status_code, 200)
        self.buy(self.basic)
        EmployerSubscription.objects.update(status='inactive', end_date=timezone.now())
        self.assertEqual(admin.delete(url + 'delete/').status_code, 400)
        self.assertEqual(EmployerSubscription.objects.count(), 1)
        self.assertEqual(admin.delete(f'/dashboard/subscription/plans/{self.premium.id}/delete/').status_code, 204)

    def test_reports_ignore_unpaid_orders(self):
        self.buy(self.basic)
        self.finish()
        self.start(self.premium)
        self.buy(self.basic)
        report = self.api(self.admin).get('/dashboard/salesReport/').data
        self.assertEqual((report['total_revenue'], report['total_subscribers'], report['activeSubscribers'], len(report['sales'])),
                         (199.98, 1, 1, 2))
        now = timezone.localtime()
        growth = self.api(self.admin).get('/dashboard/subscription-growth/', {'year': now.year}).data
        self.assertEqual(growth[now.strftime('%B').lower()], {'no_employers': 1, 'payments': 199.98, 'payments_usd': 0})
