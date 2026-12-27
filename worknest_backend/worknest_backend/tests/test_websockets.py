import json

from asgiref.sync import async_to_sync, sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase

from backend.asgi import application
from chat.models import ChatMessage, Notifications
from .base import PortalData


class WebSocketTests(PortalData, TransactionTestCase):
    def approve(self, value=True):
        self.approval.is_approved = value
        self.approval.save()

    def chat_url(self, user):
        return f'/ws/chat/{self.candidate.id}/{self.employer.id}/{user.id}/'

    def socket(self, url, token=None):
        return WebsocketCommunicator(
            application, url, subprotocols=['access_token', token] if token else [])

    async def connected(self, url, token=None):
        ws = self.socket(url, token)
        accepted, _ = await ws.connect()
        await ws.disconnect()
        return accepted

    async def drain(self, ws):
        messages = []
        while not await ws.receive_nothing(timeout=0.1):
            messages.append(json.loads(await ws.receive_from()))
        return messages

    def test_connections_that_must_be_refused(self):
        notif = f'/ws/notification/{self.cand_user.id}/'
        cases = {
            'chat, no token': (self.chat_url(self.cand_user), None),
            'chat, bad token': (self.chat_url(self.cand_user), 'not.a.token'),
            'chat, other candidate': (self.chat_url(self.cand_user), self.token(self.other_cand_user)),
            'chat, other employer': (self.chat_url(self.emp_user), self.token(self.other_emp_user)),
            'notifications, no token': (notif, None),
            "notifications, someone else's": (notif, self.token(self.other_cand_user)),
        }
        for label, args in cases.items():
            with self.subTest(label):
                self.assertFalse(async_to_sync(self.connected)(*args))

    def test_blocked_user_is_refused(self):
        token = self.token(self.cand_user)
        self.cand_user.is_active = False
        self.cand_user.save()
        self.assertFalse(async_to_sync(self.connected)(self.chat_url(self.cand_user), token))

    def test_sender_cannot_be_forged(self):
        self.approve()
        async def run():
            ws = self.socket(self.chat_url(self.cand_user), self.token(self.cand_user))
            accepted, subprotocol = await ws.connect()
            self.assertTrue(accepted)
            self.assertEqual(subprotocol, 'access_token')
            await self.drain(ws)
            await ws.send_to(json.dumps({
                'message': 'hello', 'sendername': 'emp1', 'se_id': self.emp_user.id,
                'sender_id': self.emp_user.id, 'reciverId': self.other_cand_user.id}))
            messages = await self.drain(ws)
            await ws.disconnect()
            return messages
        sent = [m for m in async_to_sync(run)() if m.get('message') == 'hello']
        self.assertEqual([(m['sendername'], m['se_id']) for m in sent], [('cand1', self.cand_user.id)])
        saved = ChatMessage.objects.get(message='hello')
        self.assertEqual((saved.sendername, saved.se_id), ('cand1', self.cand_user.id))
        self.assertFalse(Notifications.objects.filter(user=self.other_cand_user).exists())
        self.assertTrue(Notifications.objects.filter(user=self.emp_user, message__contains='hello').exists())

    def test_notifications_do_not_cross_between_user_and_profile_ids(self):
        from channels.layers import get_channel_layer

        async def run():
            ws = self.socket(f'/ws/notification/{self.cand_user.id}/', self.token(self.cand_user))
            accepted, _ = await ws.connect()
            self.assertTrue(accepted)
            initial = json.loads(await ws.receive_from())
            for group_id, text in ((self.candidate.id, 'not yours'), (self.cand_user.id, 'yours')):
                await get_channel_layer().group_send(f'notification_{group_id}', {
                    'type': 'notify_message', 'message': {'text': text}, 'unread_count': 1})
            received = await self.drain(ws)
            await ws.disconnect()
            return initial, received
        self.assertNotEqual(self.candidate.id, self.cand_user.id)
        initial, received = async_to_sync(run)()
        self.assertEqual([n['message'] for n in initial['notifications']], ['cand1 only'])
        self.assertEqual([m['message']['text'] for m in received], ['yours'])

    def chat(self, script):
        """Run a script with both sides' windows; returns nothing, asserts inside."""
        async def run():
            cand = self.socket(self.chat_url(self.cand_user), self.token(self.cand_user))
            emp = self.socket(self.chat_url(self.emp_user), self.token(self.emp_user))
            await script(cand, emp)
        async_to_sync(run)()

    def test_presence_read_state_and_delivery(self):
        self.approve()

        async def script(cand, emp):
            await cand.connect()
            first = await self.drain(cand)
            self.assertEqual(first[0]['type'], 'history')
            self.assertNotIn(True, [m.get('online') for m in first])
            await cand.send_to(json.dumps({'message': 'anyone?', 'client_id': 'a'}))
            sent = (await self.drain(cand))[0]
            self.assertEqual((sent['client_id'], sent['is_read']), ('a', False))

            await emp.connect()
            history = (await self.drain(emp))[0]['messages']
            self.assertEqual([m['message'] for m in history], ['private', 'anyone?'])
            self.assertEqual([m['online'] for m in await self.drain(cand)], [True])
            await emp.send_to(json.dumps({'message': 'hello'}))
            received = (await self.drain(cand))[0]
            self.assertEqual((received['message'], received['is_read']), ('hello', True))

            second = self.socket(self.chat_url(self.emp_user), self.token(self.emp_user))
            await second.connect()
            await second.disconnect()
            self.assertTrue((await self.drain(cand))[-1]['online'])  # the first window is still open
            await emp.disconnect()
            self.assertFalse((await self.drain(cand))[-1]['online'])
            await cand.disconnect()
        self.chat(script)
        self.assertFalse(ChatMessage.objects.filter(is_read=False).exists())
        # Only the message sent while the other window was closed rings the bell.
        self.assertEqual(Notifications.objects.filter(message__startswith='New message').count(), 1)

    def test_bad_messages_are_refused(self):
        async def script(cand, emp):
            await cand.connect()
            await emp.connect()
            await self.drain(cand)
            for text in ('not json', '[]', '{}', json.dumps({'message': 'x' * 5000}),
                         json.dumps({'message': 'not approved'}),
                         json.dumps({'message': 'x', 'file_url': 'https://evil.example.com/a.png'})):
                await cand.send_to(text)
                self.assertEqual([m['type'] for m in await self.drain(cand)], ['error'], text[:30])
            await cand.disconnect()
            await emp.disconnect()
        self.chat(script)
        self.assertEqual(ChatMessage.objects.count(), 1)

    def test_approval_updates_the_open_window_and_the_bell(self):
        async def script(cand, emp):
            bell = self.socket(f'/ws/notification/{self.cand_user.id}/', self.token(self.cand_user))
            await bell.connect()
            await cand.connect()
            await self.drain(cand)
            await self.drain(bell)
            post = sync_to_async(self.api(self.emp_user).post)
            response = await post(f'/api/empjob/approveChat/{self.approval.id}/', {'action': 'rejected'}, format='json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual([m['type'] for m in await self.drain(cand)], ['approval'])
            note = (await self.drain(bell))[0]
            self.assertIn('declined', note['message']['text'])
            self.assertEqual(note['unread_count'], 2)
            await cand.disconnect()
            await bell.disconnect()
        self.chat(script)
        self.approval.refresh_from_db()
        self.assertTrue(self.approval.is_rejected)
