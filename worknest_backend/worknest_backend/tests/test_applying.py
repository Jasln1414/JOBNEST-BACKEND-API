from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from Empjob.models import Answer, ApplicationUpdate, ApplyedJobs, Jobs, Question
from .base import PortalData


class ApplyingTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.open_job = Jobs.objects.create(title='Asks', experience='1', employer=self.employer)
        self.first, self.second = (Question.objects.create(job=self.open_job, text=text) for text in ('Why?', 'When?'))

    def apply(self, answers, job=None):
        return self.api(self.cand_user).post(f'/api/empjob/applyjob/{(job or self.open_job).id}/', {'answers': answers}, format='json')

    def test_every_question_must_be_answered(self):
        for answers in ([], None, 'x', [{'question': self.first.id, 'answer_text': 'Because'}],
                        [{'question': self.first.id, 'answer_text': 'Because'}, {'question': self.second.id, 'answer_text': '  '}]):
            self.assertEqual(self.apply(answers).status_code, 400)
        self.assertFalse(ApplyedJobs.objects.filter(job=self.open_job).exists())
        self.assertFalse(Answer.objects.exists())

    def test_answers_are_saved_once_and_shown_to_the_employer(self):
        answers = [{'question': self.first.id, 'answer_text': ' Because '}, {'question': self.second.id, 'answer_text': 'Now'}]
        for _ in range(2):
            self.assertEqual(self.apply(answers).status_code, 200)
        self.assertEqual(list(Answer.objects.order_by('question').values_list('question_text', 'answer_text')),
                         [('Why?', 'Because'), ('When?', 'Now')])
        self.assertEqual(ApplyedJobs.objects.filter(job=self.open_job).count(), 1)
        shown = self.api(self.emp_user).get('/api/empjob/getApplicationjobs/')
        self.assertContains(shown, 'Because')

    def test_closed_jobs_take_no_applications(self):
        closed = Jobs.objects.create(title='Closed', experience='1', employer=self.employer, active=False)
        over = Jobs.objects.create(title='Over', experience='1', employer=self.employer,
                                   applyBefore=timezone.now().date() - timedelta(days=2))
        for job in (closed, over):
            self.assertEqual(self.apply([], job).status_code, 400)

    def ask(self, **data):
        return Question.objects.create(job=self.asking_job, **data)

    def test_each_kind_of_answer_is_checked(self):
        self.asking_job = Jobs.objects.create(title='Kinds', experience='1', employer=self.employer)
        one = self.ask(text='Level?', question_type='SINGLE', options=['Junior', 'Senior'])
        many = self.ask(text='Tools?', question_type='MULTIPLE', options=['Git', 'Docker', 'AWS'])
        yes = self.ask(text='Remote?', question_type='YES_NO')
        number = self.ask(text='Years?', question_type='NUMBER')
        extra = self.ask(text='More?', required=False)
        good = {one: 'Senior', many: ['AWS', 'Git'], yes: 'Yes', number: '3.5', extra: ''}
        send = lambda given: self.apply([{'question': q.id, 'answer_text': a} for q, a in given.items()], self.asking_job)
        for question, wrong in ((one, 'Boss'), (one, ['Junior', 'Senior']), (many, ['Git', 'Word']), (many, []),
                                (yes, 'Maybe'), (number, 'three'), (number, 'NaN'), (number, '')):
            with self.subTest(question=question.text, wrong=wrong):
                self.assertEqual(send({**good, question: wrong}).status_code, 400)
        self.assertFalse(Answer.objects.exists())
        self.assertEqual(send(good).status_code, 200)
        self.assertEqual({a.question: a.answer_text for a in Answer.objects.all()},
                         {one: 'Senior', many: 'Git\nAWS', yes: 'Yes', number: '3.5'})
        mine = self.api(self.cand_user).get('/api/empjob/getApplyedjobs/').data[0]
        self.assertEqual(mine['answers'][1]['options'], ['Git', 'Docker', 'AWS'])
        self.assertEqual(len(mine['answers']), 4)
        self.assertEqual([row['status'] for row in mine['history']], ['Application Send'])

    def test_questions_are_saved_with_the_job(self):
        from django.utils import timezone as tz
        from payment.models import EmployerSubscription, SubscriptionPlan
        plan = SubscriptionPlan.objects.create(name='standard', price=999, job_limit=9)
        EmployerSubscription.objects.create(employer=self.employer, plan=plan, status='active', job_limit=9,
                                            end_date=tz.now() + timedelta(days=9))
        post = lambda question: self.api(self.emp_user).post(
            '/api/empjob/postjob/', {'title': 'New one', 'experience': '1', 'questions': [question]}, format='json').status_code
        self.assertEqual(post({'text': 'Tools?', 'question_type': 'SINGLE', 'options': ['Git', ' Git ']}), 400)
        self.assertEqual(post({'text': 'Tools?', 'question_type': 'SINGLE'}), 400)
        self.assertEqual(post({'text': 'Tools?', 'question_type': 'OTHER'}), 400)
        self.assertEqual(post({'text': 'Why?', 'question_type': 'TEXT', 'options': None}), 201)
        self.assertEqual(post({'text': 'Tools?', 'question_type': 'MULTIPLE', 'options': ['Git', ' AWS ', ''],
                               'help_text': 'Pick all', 'required': False}), 201)
        saved = Question.objects.latest('id')
        self.assertEqual((saved.options, saved.help_text, saved.required), (['Git', 'AWS'], 'Pick all', False))

    def test_status_history_and_messages(self):
        def change(value):
            return self.api(self.emp_user).post(f'/api/empjob/applicationStatus/{self.application.id}/', {
                'status': value, 'job_id': self.job.id, 'candidate_id': self.candidate.id}, format='json').data['status']
        ApplicationUpdate.objects.all().delete()  # as if applied before the history existed
        with mock.patch('Empjob.api.views.send_acceptance_mail.delay') as email:
            for value in ('Application Viewed', 'Application Viewed', 'ShortListed'):
                self.assertEqual(change(value), value)
            self.assertEqual(change('Resume Viewed'), 'ShortListed')  # reading again does not undo it
            email.assert_not_called()
            change('Accepted')
            email.assert_called_once_with('cand1@example.com', 'emp1', 'Dev')
        rows = self.api(self.cand_user).get('/api/empjob/getApplyedjobs/').data[0]['history']
        self.assertEqual([row['status'] for row in rows],
                         ['Application Send', 'Application Viewed', 'ShortListed', 'Accepted'])
        news = [n.message for n in self.cand_user.notifications_set.all()] if hasattr(self.cand_user, 'notifications_set') else []
        self.assertEqual(sum('shortlisted for Dev' in text for text in news), 1 if news else 0)


class CodeOnPageTests(PortalData, TestCase):
    def ask(self, **extra):
        return self.api().post('/api/account/forgot_pass/', {'email': 'cand1@example.com'}, format='json', **extra).data

    def test_codes_are_shown_only_when_turned_on_and_only_on_this_computer(self):
        self.assertNotIn('local_code', self.ask())
        with override_settings(SHOW_CODES_ON_PAGE=True):
            self.assertNotIn('local_code', self.ask(REMOTE_ADDR='10.0.0.5'))
            code = self.ask()['local_code']
            done = self.api().post('/api/account/verify-otp/', {'email': 'cand1@example.com', 'otp': code}, format='json')
            self.assertEqual(done.status_code, 200)
