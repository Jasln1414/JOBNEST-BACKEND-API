import base64
import json
import struct
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from Interview.api.views import when_text
from Interview.models import InterviewShedule
from chat.models import Notifications
from .base import PortalData


def read_token(token):
    """What ZegoCloud does with a token: unpack, decrypt, read the JSON."""
    data = base64.b64decode(token[2:])
    expire, iv_length = struct.unpack('>qH', data[:10])
    iv, body = data[10:10 + iv_length], data[12 + iv_length:]
    assert struct.unpack('>H', data[10 + iv_length:12 + iv_length])[0] == len(body)
    cipher = Cipher(algorithms.AES(settings.ZEGO_SERVER_SECRET.encode()), modes.CBC(iv)).decryptor()
    text = cipher.update(body) + cipher.finalize()
    return expire, json.loads(text[:-text[-1]])


class InterviewTests(PortalData, TestCase):
    def setUp(self):
        super().setUp()
        self.interview = self.add_interview(timezone.now())

    def add_interview(self, date):
        return InterviewShedule.objects.create(
            candidate=self.candidate, employer=self.employer, job=self.job, date=date)

    def enter(self, user, interview=None):
        return self.api(user).post(f'/api/interview/room/{(interview or self.interview).id}/')

    def set_status(self, user, action):
        return self.api(user).post(
            f'/api/interview/status/{self.interview.id}/', {'action': action}, format='json').status_code

    def move(self, **ago):
        InterviewShedule.objects.filter(id=self.interview.id).update(date=timezone.now() - timedelta(**ago))

    def test_both_people_get_the_same_room_and_their_own_token(self):
        employer, candidate = self.enter(self.emp_user), self.enter(self.cand_user)
        self.assertEqual((employer.status_code, candidate.status_code), (200, 200))
        self.assertEqual(employer.data['room_id'], candidate.data['room_id'])
        self.assertEqual(employer.data['room_id'], self.enter(self.emp_user).data['room_id'])
        self.assertEqual((employer.data['role'], candidate.data['role']), ('employer', 'candidate'))
        for user, response in ((self.emp_user, employer), (self.cand_user, candidate)):
            self.assertNotIn(settings.ZEGO_SERVER_SECRET, json.dumps(response.data))
            expire, body = read_token(response.data['token'])
            self.assertEqual((body['user_id'], body['app_id'], body['expire']),
                             (f'user-{user.id}', settings.ZEGO_APP_ID, expire))

    def test_room_is_closed_to_others_and_at_other_times(self):
        for user in (None, self.other_cand_user, self.other_emp_user):
            self.assertIn(self.enter(user).status_code, (401, 404))
        self.move(minutes=-30)
        self.assertEqual(self.enter(self.cand_user).status_code, 409)
        self.move(minutes=-5)
        self.assertEqual(self.enter(self.cand_user).status_code, 200)
        self.set_status(self.emp_user, 'Rejected')
        self.assertEqual(self.enter(self.cand_user).status_code, 409)

    @override_settings(ZEGO_SERVER_SECRET='')
    def test_room_without_video_settings(self):
        self.assertEqual(self.enter(self.emp_user).status_code, 503)

    def test_employer_entering_calls_the_candidate_once(self):
        self.enter(self.cand_user)
        calls = Notifications.objects.filter(user=self.cand_user, message__contains=f'/interview/{self.interview.id}')
        self.assertEqual(calls.count(), 0)
        self.enter(self.emp_user)
        self.enter(self.emp_user)
        self.assertEqual(calls.count(), 1)

    def test_employer_completes_then_decides(self):
        self.assertEqual(self.set_status(self.emp_user, 'Completed'), 200)
        self.assertEqual(self.set_status(self.emp_user, 'Accepted'), 200)
        self.assertEqual(self.set_status(self.cand_user, 'Completed'), 409)
        self.interview.refresh_from_db()
        self.assertEqual(self.interview.status, 'Accepted')

    def test_missed_only_when_really_missed(self):
        self.assertEqual(self.set_status(self.emp_user, 'Missed'), 409)
        self.move(minutes=20)
        InterviewShedule.objects.update(attended=True)
        self.assertEqual(self.set_status(self.emp_user, 'Missed'), 409)
        InterviewShedule.objects.update(attended=False)
        before = Notifications.objects.count()
        for _ in range(2):
            self.assertEqual(self.set_status(self.emp_user, 'Missed'), 200)
        self.assertEqual(Notifications.objects.count(), before + 1)

    def schedule(self, date, **extra):
        return self.api(self.emp_user).post('/api/interview/schedule/', {
            'candidate': self.candidate.id, 'job': self.job.id, 'application_id': self.application.id,
            'date': date, **extra}, format='json')

    def test_schedule_survives_a_stopped_mail_queue_and_names_the_zone(self):
        with mock.patch('Interview.api.views.send_shedule_mail.delay', side_effect=ConnectionError):
            response = self.schedule('2099-12-31T11:40:00Z', time_zone='Asia/Kolkata')
        self.assertEqual(response.status_code, 201)
        self.assertIn('31 Dec 2099, 5:10 PM IST', Notifications.objects.filter(user=self.cand_user).first().message)
        self.assertEqual(self.schedule('2020-01-01T00:00:00Z').status_code, 400)

    def test_unknown_zone_falls_back(self):
        date = datetime(2026, 12, 31, 17, tzinfo=dt_timezone.utc)
        for zone in ('Nowhere/City', '../../etc/passwd', '', None):
            self.assertEqual(when_text(date, zone), '31 Dec 2026, 10:30 PM IST')
