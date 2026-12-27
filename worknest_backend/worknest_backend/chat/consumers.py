"""WebSocket consumers for the chat window and the notification bell.

Both take the user from the login token (see chat.auth), never from the URL or
the message.
"""
import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from chat.auth import SUBPROTOCOL
from chat.models import ChatMessage, ChatRoom, Notifications
from chat.utils import notify_user
from Empjob.models import Approvals
from user_account.models import Candidate, Employer

MAX_MESSAGE_LENGTH = 4000
MEDIA_PREFIX = 'https://res.cloudinary.com/'  # where /chat/upload/ stores files
NOTIFICATIONS_SHOWN = 50


class SafeJsonConsumer(AsyncJsonWebsocketConsumer):
    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        try:
            content = json.loads(text_data or '')
        except ValueError:
            content = None
        if isinstance(content, dict):
            await self.receive_json(content)
        else:
            await self.send_json({'type': 'error', 'error': 'Invalid message'})


class ChatConsumer(SafeJsonConsumer):
    """One open chat window between a candidate and an employer.

    Sends to the browser: history, message, presence, approval, error.
    """

    async def connect(self):
        self.joined = False
        self.peer_online = False
        self.user = self.scope['user']
        kwargs = self.scope['url_route']['kwargs']
        if not await self.load_room(kwargs['candidate_id'], kwargs['employer_id']):
            await self.close()
            return
        self.group = f"chat_{kwargs['candidate_id']}_{kwargs['employer_id']}"
        await self.accept(subprotocol=SUBPROTOCOL)
        self.joined = True
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.send_json({'type': 'history', 'messages': await self.open_history()})
        await self.announce(online=True, ask=True)

    async def disconnect(self, close_code):
        if self.joined:
            await self.channel_layer.group_discard(self.group, self.channel_name)
            await self.announce(online=False)

    async def receive_json(self, content, **kwargs):
        text = str(content.get('message') or '').strip()
        file_url = str(content.get('file_url') or '')
        client_id = content.get('client_id')
        if file_url and not (file_url.startswith(MEDIA_PREFIX) and len(file_url) <= 255):
            error = 'This file cannot be sent'
        elif not text and not file_url:
            error = 'Message content is required'
        elif len(text) > MAX_MESSAGE_LENGTH:
            error = 'This message is too long'
        elif not await self.may_send():
            error = 'The employer has not approved this chat yet'
        else:
            saved = await self.save_message(text, file_url)
            await self.channel_layer.group_send(self.group, {
                'type': 'chat_message', 'data': {**saved, 'client_id': client_id}})
            return
        await self.send_json({'type': 'error', 'error': error, 'client_id': client_id})

    # ---- events from the group ----
    async def chat_message(self, event):
        await self.send_json({'type': 'message', **event['data']})

    async def chat_approval(self, event):
        await self.send_json({'type': 'approval'})

    async def chat_presence(self, event):
        if event['user_id'] == self.user.id:
            # Another window of this user closed, but this one is still open.
            if not event['online']:
                await self.announce(online=True)
            return
        self.peer_online = event['online']
        await self.send_json({'type': 'presence', 'online': event['online']})
        if event['ask']:
            await self.announce(online=True)

    async def announce(self, online, ask=False):
        """Presence goes through the channel layer, so it works across server processes."""
        await self.channel_layer.group_send(self.group, {
            'type': 'chat_presence', 'user_id': self.user.id, 'online': online, 'ask': ask})

    # ---- database ----
    @database_sync_to_async
    def load_room(self, candidate_id, employer_id):
        self.candidate = Candidate.objects.select_related('user').filter(id=candidate_id).first()
        self.employer = Employer.objects.select_related('user').filter(id=employer_id).first()
        if not self.candidate or not self.employer or not self.user.id:
            return False
        if self.user.id == self.candidate.user_id:
            self.recipient = self.employer.user
        elif self.user.id == self.employer.user_id:
            self.recipient = self.candidate.user
        else:
            return False
        pair = {'candidate': self.candidate, 'employer': self.employer}
        self.room = (ChatRoom.objects.filter(**pair).order_by('id').first()
                     or ChatRoom.objects.create(**pair))
        return True

    @database_sync_to_async
    def open_history(self):
        messages = ChatMessage.objects.filter(chatroom=self.room)
        messages.filter(is_read=False).exclude(se_id=self.user.id).update(is_read=True)
        return [self.as_dict(m) for m in messages.order_by('timestamp', 'id')]

    @database_sync_to_async
    def may_send(self):
        if self.user.id == self.employer.user_id:
            return True
        return Approvals.objects.filter(
            candidate=self.candidate, employer=self.employer, is_approved=True).exists()

    @database_sync_to_async
    def save_message(self, text, file_url):
        message = ChatMessage.objects.create(
            chatroom=self.room, message=text, file_url=file_url or None,
            sendername=self.user.full_name, se_id=self.user.id,
            is_send=True, is_read=self.peer_online)
        if not self.peer_online:
            notify_user(self.recipient,
                        f"New message from {self.user.full_name}: {text or 'sent a file'}",
                        sender=self.user.full_name, chat_id=self.group)
        return self.as_dict(message)

    @staticmethod
    def as_dict(message):
        return {
            'id': message.id,
            'message': message.message,
            'file_url': message.file_url,
            'sendername': message.sendername,
            'se_id': message.se_id,
            'is_read': message.is_read,
            'timestamp': message.timestamp.isoformat() if message.timestamp else None,
        }


class NotificationConsumer(SafeJsonConsumer):
    async def connect(self):
        self.group = None
        user_id = self.scope['user'].id
        if str(user_id) != self.scope['url_route']['kwargs']['user_id']:
            await self.close()
            return
        self.group = f'notification_{user_id}'
        await self.accept(subprotocol=SUBPROTOCOL)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.send_json(await self.initial_data(user_id))

    async def disconnect(self, close_code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        """The bell only listens."""

    async def notify_message(self, event):
        await self.send_json({
            'type': 'notification',
            'message': event['message'],
            'unread_count': event['unread_count'],
        })

    @database_sync_to_async
    def initial_data(self, user_id):
        notifications = Notifications.objects.filter(user_id=user_id)
        return {
            'type': 'initial_data',
            'unread_count': notifications.filter(is_read=False).count(),
            'notifications': [
                {'id': n.id, 'message': n.message, 'is_read': n.is_read,
                 'created_at': n.created_at.isoformat()}
                for n in notifications[:NOTIFICATIONS_SHOWN]
            ],
        }
