"""Plans that an admin gives to a user, and how they end."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from careers.models import CandidatePlan, CandidateSubscription
from careers.tasks import expire_pro
from chat.models import Notifications
from payment.models import EmployerSubscription, Payment, SubscriptionPlan
from .base import PortalData

STRIPE = {'STRIPE_SECRET_KEY': 'rk_test_x'}
PLAN = '/api/careers/plan/'


class UserPlanTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.basic = SubscriptionPlan.objects.create(name='basic', description='b', price=99, job_limit=3)
        self.pro_plan = CandidatePlan.objects.get()
        self.at_stripe = []
        answer = lambda data: SimpleNamespace(to_dict=lambda: data)
        self.stripe = mock.Mock()
        self.stripe.v1.subscriptions.list.side_effect = lambda params: answer({'data': self.at_stripe})
        self.stripe.v1.customers.create.return_value.id = 'cus_1'
        self.stripe.v1.checkout.sessions.list.return_value = answer({'data': []})
        self.stripe.v1.checkout.sessions.create.return_value.url = 'https://checkout.stripe.com/x'
        patcher = mock.patch('careers.billing.client', return_value=self.stripe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, kind, user, by=None, **data):
        return self.api(by or self.admin).post(f'/dashboard/user-plans/{kind}/{user.id}/', data, format='json')

    def pro(self):
        return self.api(self.cand_user).get(PLAN).data

    def told(self, user):
        return Notifications.objects.filter(user=user, message__contains='has ended').count()

    def stripe_has(self, status, ends):
        self.at_stripe[:] = [{'id': 'sub_1', 'status': status, 'created': 1,
                              'items': {'data': [{'current_period_end': int(ends.timestamp())}]}}]

    def test_only_admins(self):
        for user in (self.emp_user, self.cand_user, None):
            api = self.api(user)
            for answer in (api.get('/dashboard/user-plans/'), api.get(f'/dashboard/user-plans/candidate/{self.candidate.id}/'),
                           api.post(f'/dashboard/user-plans/candidate/{self.candidate.id}/', {'action': 'give'})):
                self.assertIn(answer.status_code, (401, 403))
        self.assertFalse(CandidateSubscription.objects.exists())

    def test_employer_gets_a_month_that_ends(self):
        self.assertEqual(self.send('employer', self.employer, action='give', plan_id='x').status_code, 400)
        given = self.send('employer', self.employer, action='give', plan_id=self.basic.id).data['current']
        self.assertEqual((given['plan'], given['given'], given['running'], given['job_limit']), ('Basic', True, True, 3))
        self.assertEqual(round((given['ends'] - timezone.now()) / timedelta(days=1)), 30)
        self.assertEqual(self.send('employer', self.employer, action='give', plan_id=self.basic.id).status_code, 409)
        usage = lambda: self.api(self.emp_user).get('/api/empjob/job-usage/').data['has_active_subscription']
        self.assertTrue(usage())
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.api(self.admin).get('/dashboard/salesReport/').data['total_revenue'], 0)
        EmployerSubscription.objects.update(end_date=timezone.now())
        self.assertEqual((usage(), usage(), self.told(self.emp_user)), (False, False, 1))
        self.assertEqual(self.send('employer', self.employer, action='give', plan_id=self.basic.id).status_code, 200)
        self.assertFalse(self.send('employer', self.employer, action='end').data['current']['running'])
        self.assertFalse(usage())

    @override_settings(**STRIPE)
    def test_candidate_gets_a_month_that_ends(self):
        self.assertEqual(self.send('candidate', self.candidate, action='give', plan_id=self.pro_plan.id).status_code, 200)
        plan = self.pro()
        self.assertEqual((plan['is_pro'], plan['given'], plan['can_manage'], plan['limit']), (True, True, False, 100))
        self.assertEqual(self.send('candidate', self.candidate, action='give', plan_id=self.pro_plan.id).status_code, 409)
        self.assertEqual(self.api(self.cand_user).post(f'{PLAN}checkout/', {'plan_id': self.pro_plan.id}).status_code, 409)
        self.assertEqual(self.api(self.cand_user).get(f'{PLAN}manage/').status_code, 404)
        self.stripe.v1.customers.create.assert_not_called()

        CandidateSubscription.objects.update(current_period_end=timezone.now())
        self.assertEqual((expire_pro(), expire_pro(), self.told(self.cand_user)),
                         ('1 candidate plans ended.', '0 candidate plans ended.', 1))
        self.assertEqual((self.pro()['is_pro'], self.pro()['limit']), (False, 3))
        self.assertEqual(self.api(self.cand_user).post(f'{PLAN}checkout/', {'plan_id': self.pro_plan.id}).status_code, 200)  # and can buy the next
        self.stripe_has('active', timezone.now() + timedelta(days=30))
        plan = self.api(self.cand_user).get(f'{PLAN}?refresh=1').data
        self.assertEqual((plan['is_pro'], plan['given'], plan['can_manage']), (True, False, True))
        self.assertEqual(self.send('candidate', self.candidate, action='end').status_code, 409)

    @override_settings(**STRIPE)
    def test_an_old_stripe_plan_does_not_end_a_given_month(self):
        CandidateSubscription.objects.create(candidate=self.candidate, stripe_customer_id='cus_1',
                                             stripe_subscription_id='sub_1', status='canceled')
        self.stripe_has('canceled', timezone.now())
        self.assertEqual(self.send('candidate', self.candidate, action='give', plan_id=self.pro_plan.id).status_code, 200)
        self.assertTrue(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['is_pro'])
        self.assertFalse(self.send('candidate', self.candidate, action='end').data['current']['running'])
        self.assertFalse(self.pro()['is_pro'])

    @override_settings(**STRIPE)
    def test_a_paid_month_is_checked_with_stripe_when_it_is_over(self):
        CandidateSubscription.objects.create(
            candidate=self.candidate, stripe_customer_id='cus_1', stripe_subscription_id='sub_1', status='active',
            current_period_end=timezone.now() - timedelta(minutes=5))
        self.stripe_has('active', timezone.now() + timedelta(days=30))
        self.assertEqual((expire_pro(), self.pro()['is_pro']), ('0 candidate plans ended.', True))  # renewed
        self.assertEqual(self.send('candidate', self.candidate, action='give', plan_id=self.pro_plan.id).status_code, 409)
        self.assertEqual(self.send('candidate', self.candidate, action='end').status_code, 409)
        CandidateSubscription.objects.update(current_period_end=timezone.now())
        self.stripe_has('canceled', timezone.now())
        self.assertEqual((expire_pro(), self.pro()['is_pro'], self.told(self.cand_user)), ('1 candidate plans ended.', False, 1))

    def test_pro_ends_even_when_stripe_never_answers(self):
        CandidateSubscription.objects.create(candidate=self.candidate, stripe_customer_id='cus_1', status='active',
                                             current_period_end=timezone.now() - timedelta(days=3))
        self.assertFalse(self.pro()['is_pro'])

    def test_list_of_running_plans(self):
        self.send('employer', self.employer, action='give', plan_id=self.basic.id)
        self.send('candidate', self.candidate, action='give', plan_id=self.pro_plan.id)
        EmployerSubscription.objects.update(end_date=timezone.now() + timedelta(days=2))
        rows = self.api(self.admin).get('/dashboard/user-plans/').data
        self.assertEqual([(row['type'], row['plan'], row['given']) for row in rows],
                         [('employer', 'Basic', True), ('candidate', 'Pro', True)])

    def test_admin_adds_changes_and_removes_candidate_plans(self):
        api, url = self.api(self.admin), '/dashboard/candidate-plans/'
        plus = {'name': 'Plus', 'description': 'More', 'price': 399, 'price_usd': 9.99, 'checks': 300}
        for user in (self.emp_user, self.cand_user, None):
            self.assertIn(self.api(user).post(url, plus, format='json').status_code, (401, 403))
        for wrong in ({'name': 'pro'}, {'name': 'Free'}, {'name': ''}, {'price': 0}, {'price_usd': 0.1}, {'checks': 0}):
            self.assertEqual(api.post(url, {**plus, **wrong}, format='json').status_code, 400, wrong)
        made = api.post(url, plus, format='json')
        self.assertEqual((made.status_code, [p['name'] for p in api.get(url).data]), (201, ['Pro', 'Plus']))
        one = f"{url}{made.data['id']}/"
        self.assertEqual(api.patch(one, {'checks': 500, 'price_usd': None}, format='json').data['checks'], 500)
        given = self.send('candidate', self.candidate, action='give', plan_id=made.data['id']).data['current']
        self.assertEqual((given['plan'], self.pro_limit()), ('Plus', 500))
        self.assertEqual(api.delete(one).status_code, 400)
        self.assertEqual(self.pro_limit(), 500)
        extra = api.post(url, {**plus, 'name': 'Extra'}, format='json').data['id']
        self.assertEqual(api.delete(f'{url}{extra}/').status_code, 204)

    def pro_limit(self):
        return self.api(self.cand_user).get(PLAN).data['limit']
