"""Sends Django's emails through Brevo's HTTPS API, for servers where SMTP is blocked."""
import logging
from email.utils import parseaddr

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)

URL = 'https://api.brevo.com/v3/smtp/email'


class BrevoBackend(BaseEmailBackend):
    """Plain text emails without attachments, which is all WorkNest sends."""

    def send_messages(self, messages):
        return sum(self._send(message) for message in messages or [])

    def _send(self, message):
        if not message.recipients():
            return 0
        name, address = parseaddr(message.from_email)
        try:
            response = requests.post(URL, timeout=15, headers={'api-key': settings.BREVO_API_KEY}, json={
                'sender': {'name': name or 'WorkNest', 'email': address},
                'to': [{'email': email} for email in message.recipients()],
                'subject': message.subject,
                'textContent': message.body,
            })
            response.raise_for_status()
        except requests.RequestException as error:
            # Brevo's answer says what is wrong, for example a sender that is not verified.
            answer = error.response.text[:300] if error.response is not None else type(error).__name__
            logger.error('Brevo did not accept an email: %s', answer)
            if not self.fail_silently:
                raise
            return 0
        return 1
