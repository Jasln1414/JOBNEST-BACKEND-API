import io
import json
import time
from types import SimpleNamespace
from unittest import mock

import anthropic
import stripe
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from careers import ai
from careers.models import CandidatePlan, CandidateSubscription, SkillCheck
from careers.resume import find_skills, keyword_check, resume_skills
from .base import PortalData

RESUME = ('cand1 cand1@example.com +91 98765 43210 linkedin.com/in/secret-person Experience: built a shop with Django and React.js. '
          'Reduced loading time by 40%. Education: B.Tech. Skills: Python, Git, PostgreSQL and good communication with the team.')
CHECK = '/api/careers/skill-check/'
PLAN = '/api/careers/plan/'
STRIPE = {'STRIPE_SECRET_KEY': 'rk_test_x', 'STRIPE_WEBHOOK_SECRET': 'whsec_test'}


def pdf(text):
    writer = PdfWriter()
    page = writer.add_blank_page(600, 800)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    stream = DecodedStreamObject()
    stream.set_data(f'BT /F1 9 Tf 20 700 Td ({text}) Tj ET'.encode())
    page[NameObject('/Contents')] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class SkillWordsTests(SimpleTestCase):
    def test_words_are_not_confused(self):
        self.assertEqual(find_skills('JavaScript and React.js.'), ['JavaScript', 'React'])
        self.assertEqual(find_skills('C++, C# and node js'), ['C++', 'C#', 'Node.js'])
        self.assertEqual(find_skills('digital scrummage, javanese, I excel at teamwork'), ['Teamwork'])
        self.assertEqual(find_skills('MS Excel'), ['Microsoft Excel'])
        self.assertEqual(find_skills('We use Odoo daily', ['Odoo', 'SAP']), ['Odoo'])
        self.assertEqual(find_skills('Dashboard with PDF and Excel sales reports'), [])
        self.assertEqual(find_skills('Excel, sales and JSON Web Tokens over web sockets'), ['Microsoft Excel', 'Sales', 'WebSockets', 'JWT'])


class ClaimedSkillsTests(SimpleTestCase):
    """Software cannot prove a skill, but a claim without support must not look like a match."""
    PERSON = 'Jane Doe\njane@example.com github.com/jane\n'
    WORK = 'Experience\nShop assistant, 2 years. Helped customers and kept shelves tidy.\n'

    def score(self, resume, job, profile=''):
        result = keyword_check(SimpleNamespace(skills=profile), self.PERSON + resume,
                               SimpleNamespace(title='Job', about=job, responsibility=''))
        return result['score'], result['weak_skills'], result['missing_skills']

    def test_profile_only_skills_do_not_count(self):
        self.assertEqual(self.score(self.WORK, 'Java and AWS', profile='Java, AWS'), (0, [], ['Java', 'AWS']))

    def test_only_listed_skills_count_half(self):
        for listed in ('Skills\nJava, AWS\n', 'Skills: Java, AWS\n', 'TECHNICAL SKILLS\nTools: Java,\nAWS\n',
                       'I am friendly.  Skills: Java, AWS\n', 'Tools\nJava, AWS\n'):
            self.assertEqual(self.score(self.WORK + listed, 'Java and AWS'), (50, ['Java', 'AWS'], []), listed)
            self.assertEqual(self.score(listed + self.WORK, 'Java and AWS'), (50, ['Java', 'AWS'], []), listed)

    def test_used_skills_count_fully(self):
        for used in ('Projects\nBooking site, Java and AWS\n', 'Projects\nBooking site\nTools: Java, AWS\n', 'Work Experience:\nBuilt a Java service on AWS.\nSkills\nJava, AWS\n',
                     'I built a booking site in Java and moved it to AWS last year.\n'):
            self.assertEqual(self.score(used, 'Java and AWS'), (100, [], []), used)

    def test_not_yet_learned_does_not_count(self):
        for words in ('I have no experience with Java or AWS.', 'I have not used Java. I want to learn AWS.',
                      'Currently learning Java\nand AWS.', "I don't know Java, and I am eager to learn AWS"):
            self.assertEqual(self.score('Projects\n' + words, 'Java and AWS'), (0, [], ['Java', 'AWS']), words)
        self.assertEqual(self.score('Projects\nNo experience with AWS, but built a shop in Java.', 'Java and AWS'), (50, [], ['AWS']))
        self.assertEqual(self.score('Projects\nNot only used Java but also AWS. Machine learning app.', 'Java, AWS, Machine Learning'), (100, [], []))

    def test_links_are_not_skills(self):
        self.assertEqual(resume_skills('Projects\nCode: github.com/jane/python-app https://x.io/java')[0], [])


@override_settings(STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
                             'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class SkillCheckTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.job.responsibility = 'Django, PostgreSQL, Docker and Kubernetes'
        self.job.save()
        self.candidate.resume.save('cv.pdf', ContentFile(pdf(RESUME)))

    def check(self, user=None, **data):
        return self.api(user or self.cand_user).post(CHECK, data, format='json')

    def test_compares_the_resume_with_a_job(self):
        response = self.check(job_id=self.job.id)
        self.assertEqual(response.status_code, 201, response.data)
        check = response.data['check']
        self.assertEqual((check['score'], check['matched_skills'], check['missing_skills'], check['used_ai']),
                         (38, ['Django', 'PostgreSQL'], ['Docker', 'Kubernetes'], False))
        self.assertEqual(check['weak_skills'], ['PostgreSQL'])
        self.assertTrue(check['questions'])
        self.assertIsNone(self.check().data['check']['score'])

    def test_clear_problems_do_not_use_up_a_check(self):
        for content, words in ((b'%PDF-1.4 broken', 'could not open'), (pdf('scan'), 'almost no text')):
            self.candidate.resume.save('cv.pdf', ContentFile(content))
            response = self.check()
            self.assertEqual(response.status_code, 400)
            self.assertIn(words, response.data['message'])
        self.assertIn('upload your resume', self.check(self.other_cand_user).data['message'])
        self.assertEqual(self.check(job_id=99999).status_code, 404)
        self.assertEqual(self.check(self.emp_user).status_code, 403)
        self.assertEqual(self.api().get(CHECK).status_code, 401)
        self.assertEqual(SkillCheck.objects.count(), 0)

    def test_free_and_pro_limits_and_privacy(self):
        self.assertEqual([self.check().status_code for _ in range(4)], [201, 201, 201, 403])
        self.assertEqual(len(self.api(self.cand_user).get(CHECK).data['checks']), 3)
        self.assertEqual(self.api(self.other_cand_user).get(CHECK).data['checks'], [])
        plan = CandidateSubscription.objects.create(
            candidate=self.candidate, stripe_customer_id='cus_1', status='active', plan=CandidatePlan.objects.get())
        self.assertEqual(self.check().status_code, 201)
        plan.on_hold = True
        plan.save()
        self.assertEqual(self.check().status_code, 403)

    def answer(self, **changes):
        data = {'score': 140, 'summary': 'Good', 'matched_skills': ['Django'], 'missing_skills': ['Docker'], 'strengths': ['Clear'],
                'suggestions': ['Add Docker'], 'questions': [{'question': 'Why?', 'tip': 'Be brief'}]}
        return SimpleNamespace(**{'stop_reason': 'end_turn',
                                  'content': [SimpleNamespace(type='text', text=json.dumps(data))], **changes})

    @override_settings(ANTHROPIC_API_KEY='test-key')
    def test_claude_is_asked_only_with_consent_and_without_contact_details(self):
        with mock.patch.object(ai.anthropic, 'Anthropic') as client:
            create = client.return_value.beta.messages.create
            create.return_value = self.answer()
            self.assertFalse(self.check(job_id=self.job.id).data['check']['used_ai'])
            create.assert_not_called()
            check = self.check(job_id=self.job.id, use_ai=True).data['check']
            self.assertEqual((check['used_ai'], check['score'], check['summary']), (True, 100, 'Good'))
            sent = create.call_args.kwargs['messages'][0]['content']
            for private in ('cand1', '98765', 'secret-person'):
                self.assertNotIn(private, sent)
            self.assertIn('Kubernetes', sent)

    @override_settings(ANTHROPIC_API_KEY='test-key')
    def test_keywords_step_in_when_claude_cannot_answer(self):
        with mock.patch.object(ai.anthropic, 'Anthropic') as client:
            create = client.return_value.beta.messages.create
            for result in ({'return_value': self.answer(stop_reason='refusal')}, {'return_value': self.answer(content=[])},
                           {'side_effect': anthropic.APIConnectionError(request=mock.Mock())}):
                create.reset_mock(return_value=True, side_effect=True)
                create.configure_mock(**result)
                response = self.check(job_id=self.job.id, use_ai=True)
                self.assertEqual((response.status_code, response.data['check']['used_ai'], response.data['check']['score']),
                                 (201, False, 38))


class StripePlanTests(PortalData, TestCase):
    """Stripe is never contacted. Webhook signatures are checked for real."""

    def setUp(self):
        super().setUp()
        self.stripe = mock.Mock()
        self.subscriptions = []
        answers = lambda data: SimpleNamespace(to_dict=lambda: data)
        self.stripe.v1.subscriptions.list.side_effect = lambda params: answers({'data': self.subscriptions})
        self.stripe.v1.customers.create.return_value.id = 'cus_1'
        self.payments = []
        self.pro = CandidatePlan.objects.get()  # the first plan comes with the site
        self.stripe.v1.checkout.sessions.list.side_effect = lambda params: answers(
            {'data': [{'id': 'cs_old'}] if params['status'] == 'open' else self.payments})
        self.stripe.v1.invoices.list.return_value = answers({'data': []})
        self.stripe.v1.checkout.sessions.create.return_value.url = 'https://checkout.stripe.com/x'
        self.stripe.v1.charges.retrieve.return_value = answers({'customer': 'cus_1'})
        self.stripe.construct_event = stripe.StripeClient('rk_test_x').construct_event
        for item in (mock.patch('careers.billing.client', return_value=self.stripe), override_settings(**STRIPE)):
            item.enable() if hasattr(item, 'enable') else item.start()
            self.addCleanup(item.disable if hasattr(item, 'disable') else item.stop)

    def pays_once(self, days_ago=0, refunded=False, key='cs_1', plan=None):
        charge = {'created': int(time.time() - days_ago * 86400), 'refunded': refunded, 'amount': 499, 'currency': 'usd',
                  'receipt_url': 'https://pay.stripe.com/receipts/x'}
        self.payments.insert(0, {'id': key, 'mode': 'payment', 'payment_status': 'paid', 'payment_intent': {'latest_charge': charge},
                                 'metadata': {'plan': str((plan or self.pro).id)}})

    def pays(self, status='active', **more):  # the older plans, charged every month
        self.subscriptions[:] = [{'id': 'sub_1', 'status': status, 'created': 1, 'cancel_at_period_end': False,
                                  'items': {'data': [{'current_period_end': 1900000000}]}, **more}]

    def checkout(self, user=None, **data):
        return self.api(user or self.cand_user).post(f'{PLAN}checkout/', {'plan_id': self.pro.id, **data}, format='json')

    def event(self, kind, item, secret='whsec_test'):
        body = json.dumps({'id': 'evt_1', 'object': 'event', 'type': kind, 'data': {'object': item}})
        now = int(time.time())
        signature = stripe.WebhookSignature._compute_signature(f'{now}.{body}', secret)
        return self.api().post('/api/careers/stripe/webhook/', body, content_type='application/json',
                               HTTP_STRIPE_SIGNATURE=f't={now},v1={signature}').status_code

    def is_pro(self):
        return self.api(self.cand_user).get(PLAN).data['is_pro']

    def test_pays_once_and_gets_pro_only_after_stripe_confirms(self):
        found = self.api(self.cand_user).get(PLAN).data
        self.assertEqual([(p['name'], p['price'], p['price_usd'], p['checks']) for p in found['plans']], [('Pro', 199.0, 4.99, 100)])
        self.assertEqual(self.checkout().data['url'], 'https://checkout.stripe.com/x')
        sent = lambda: self.stripe.v1.checkout.sessions.create.call_args.kwargs['params']
        item = lambda currency, amount: [{'quantity': 1, 'price_data': {
            'currency': currency, 'unit_amount': amount, 'product_data': {
                'name': 'WorkNest Pro', 'description': '100 resume checks a month for 30 days', 'images': [mock.ANY]}}}]
        self.assertEqual((sent()['mode'], sent()['customer'], sent()['line_items']), ('payment', 'cus_1', item('inr', 19900)))
        self.assertNotIn('payment_method_types', sent())
        self.assertEqual(sent()['branding_settings']['display_name'], 'WorkNest')
        self.stripe.v1.checkout.sessions.expire.assert_called_once_with('cs_old')
        self.assertEqual(self.checkout(currency='USD').status_code, 200)
        self.assertEqual(sent()['line_items'], item('usd', 499))
        self.assertEqual(self.checkout(currency='EUR').status_code, 400)
        self.assertFalse(self.is_pro())
        self.pays_once()
        paid = {'id': 'cs_1', 'mode': 'payment', 'customer': 'cus_1'}
        self.assertEqual(self.event('checkout.session.completed', paid), 200)
        plan = self.api(self.cand_user).get(PLAN).data
        self.assertEqual((plan['is_pro'], plan['given'], plan['can_manage'], plan['status']), (True, False, True, 'paid'))
        self.assertAlmostEqual(plan['ends'].timestamp(), time.time() + 30 * 86400, delta=60)
        self.event('checkout.session.completed', paid)  # sent twice: still one month
        self.assertEqual(self.api(self.cand_user).get(PLAN).data['ends'], plan['ends'])
        self.assertEqual(self.checkout().status_code, 409)

    def test_chooses_between_plans_of_the_admin(self):
        plus = CandidatePlan.objects.create(name='Plus', description='d', price=399, price_usd=None, checks=9999)
        old = CandidatePlan.objects.create(name='Old', description='d', price=99, checks=5, on_sale=False)
        names = lambda: [p['name'] for p in self.api(self.cand_user).get(PLAN).data['plans']]
        self.assertEqual(names(), ['Pro', 'Plus'])
        self.assertEqual([self.checkout(plan_id=p).status_code for p in (old.id, 0, 'x', None)], [400] * 4)
        self.assertEqual(self.checkout(plan_id=plus.id, currency='USD').status_code, 400)  # no dollar price
        self.assertEqual(self.checkout(plan_id=plus.id).status_code, 200)
        sent = self.stripe.v1.checkout.sessions.create.call_args.kwargs['params']
        self.assertEqual((sent['metadata'], sent['line_items'][0]['price_data']['unit_amount']), ({'plan': plus.id}, 39900))
        self.pays_once(days_ago=29, plan=plus)
        found = self.api(self.cand_user).get(f'{PLAN}?refresh=1').data
        self.assertEqual((found['plan'], found['limit'], found['is_pro']), ('Plus', 9999, True))
        CandidatePlan.objects.filter(id=plus.id).update(on_sale=False)
        self.assertEqual(names(), ['Pro', 'Plus'])  # who has it still sees it
        self.assertEqual(self.checkout().status_code, 409)
        self.payments[0]['payment_intent']['latest_charge']['created'] -= 2 * 86400
        self.api(self.cand_user).get(f'{PLAN}?refresh=1')
        self.assertEqual((names(), self.checkout().status_code), (['Pro'], 200))
        self.pays_once(key='cs_2')
        self.assertEqual(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['plan'], 'Pro')

    def test_a_paid_month_ends_and_the_next_can_be_bought(self):
        self.checkout()
        self.pays_once(days_ago=29)
        self.assertTrue(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['is_pro'])
        CandidateSubscription.objects.update(current_period_end=timezone.now())
        self.payments[0]['payment_intent']['latest_charge']['created'] -= 2 * 86400
        for address in (PLAN, f'{PLAN}?refresh=1'):
            plan = self.api(self.cand_user).get(address).data
            self.assertEqual((plan['is_pro'], plan['can_manage'], plan['status']), (False, False, 'expired'))
        self.assertEqual(self.api(self.cand_user).get(f'{PLAN}manage/').status_code, 404)
        self.assertEqual(self.checkout().status_code, 200)
        self.pays_once(key='cs_2')
        self.assertTrue(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['is_pro'])

    def test_a_slow_bank_payment_is_not_paid_twice(self):
        self.checkout()
        self.payments.append({'id': 'cs_1', 'mode': 'payment', 'payment_status': 'unpaid', 'payment_intent': {'status': 'processing'}})
        self.assertEqual(self.checkout().status_code, 409)
        self.assertFalse(self.is_pro())
        self.payments[0]['payment_intent']['status'] = 'requires_payment_method'
        self.assertEqual(self.checkout().status_code, 200)

    def test_a_refunded_month_does_not_count(self):
        self.checkout()
        self.pays_once()
        self.api(self.cand_user).get(f'{PLAN}?refresh=1')
        self.payments[0]['payment_intent']['latest_charge']['refunded'] = True
        self.event('charge.refunded', {'customer': 'cus_1', 'refunded': True})
        self.assertFalse(self.is_pro())
        CandidateSubscription.objects.update(on_hold=False)  # the admin takes the hold away
        self.assertFalse(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['is_pro'])

    def test_false_messages_are_refused(self):
        self.checkout()
        self.pays()
        self.assertEqual(self.event('invoice.paid', {'customer': 'cus_1'}, secret='whsec_wrong'), 400)
        self.assertFalse(self.is_pro())
        self.assertEqual(self.event('invoice.paid', {'customer': 'cus_unknown'}), 200)

    def test_return_page_works_without_the_webhook(self):
        self.checkout()
        self.pays()
        self.assertTrue(self.api(self.cand_user).get(f'{PLAN}?refresh=1').data['is_pro'])

    def test_cancel_failed_payment_refund_and_dispute(self):
        self.checkout()
        self.pays(cancel_at_period_end=True)
        self.event('customer.subscription.updated', {'customer': 'cus_1'})
        self.assertEqual([self.api(self.cand_user).get(PLAN).data[k] for k in ('is_pro', 'cancelled')], [True, True])
        for status in ('past_due', 'canceled'):
            self.pays(status)
            self.event('invoice.payment_failed', {'customer': 'cus_1'})
            self.assertFalse(self.is_pro())
        self.pays()
        self.event('invoice.paid', {'customer': 'cus_1'})
        self.event('charge.refunded', {'customer': 'cus_1', 'refunded': False})
        self.assertTrue(self.is_pro())
        self.event('charge.dispute.created', {'charge': 'ch_1', 'status': 'needs_response'})
        self.assertFalse(self.is_pro())
        self.assertEqual(self.checkout().status_code, 403)
        self.event('charge.dispute.closed', {'charge': 'ch_1', 'status': 'won'})
        self.assertTrue(self.is_pro())

    def test_shows_what_was_paid(self):
        api = self.api(self.cand_user)
        self.assertEqual(api.get(f'{PLAN}manage/').status_code, 404)
        self.checkout()
        self.pays_once()
        api.get(f'{PLAN}?refresh=1')
        bill = {'id': 'in_1', 'created': 1, 'status': 'paid', 'total': 19900, 'currency': 'inr', 'hosted_invoice_url': 'https://x'}
        self.stripe.v1.invoices.list.return_value = SimpleNamespace(to_dict=lambda: {'data': [bill, {**bill, 'status': 'draft'}]})
        found = api.get(f'{PLAN}manage/').data['bills']
        self.assertEqual([(b['amount'], b['currency'], b['status']) for b in found], [(4.99, 'USD', 'paid'), (199.0, 'INR', 'paid')])
        self.assertEqual(self.api(self.other_cand_user).get(f'{PLAN}manage/').status_code, 404)
        self.assertEqual(self.api(self.emp_user).get(f'{PLAN}manage/').status_code, 403)
        self.assertEqual(self.client.get(f'{PLAN}manage/').status_code, 401)

    def test_only_candidates_and_only_when_set_up(self):
        self.assertEqual(self.checkout(self.emp_user).status_code, 403)
        self.stripe.v1.customers.create.side_effect = stripe.APIConnectionError('down')
        self.assertEqual(self.checkout().status_code, 502)
        with override_settings(STRIPE_SECRET_KEY=''):
            self.assertEqual(self.checkout().status_code, 503)
            self.assertFalse(self.api(self.cand_user).get(PLAN).data['can_pay'])
        with override_settings(STRIPE_WEBHOOK_SECRET=''):
            self.assertEqual(self.event('invoice.paid', {}), 503)
