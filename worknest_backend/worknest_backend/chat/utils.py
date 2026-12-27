import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

from chat.models import Notifications

logger = logging.getLogger(__name__)


def push(group, event):
    """Send a live event once the current transaction is saved.

    Live updates are extra: if Redis is down, the request itself still succeeds.
    """
    def send():
        try:
            async_to_sync(get_channel_layer().group_send)(group, event)
        except Exception:
            logger.exception('Live update to %s failed', group)
    transaction.on_commit(send)


def notify_user(user, text, sender='WorkNest', chat_id=None):
    """Save a notification and show it at once if the user is online."""
    notification = Notifications.objects.create(user=user, message=text)
    push(f'notification_{user.id}', {
        'type': 'notify_message',
        'message': {
            'id': notification.id,
            'text': text,
            'sender': sender,
            'is_read': False,
            'timestamp': notification.created_at.isoformat(),
            'chat_id': chat_id,
        },
        'unread_count': Notifications.objects.filter(user=user, is_read=False).count(),
    })
    return notification
