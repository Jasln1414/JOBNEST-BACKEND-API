# email.py

from django.core.mail import send_mail
from django.conf import settings
from user_account import otp as otp_codes
from user_account.models import User
import logging

logger = logging.getLogger(__name__)


def send_otp_via_mail(email, subject='Welcome to WorkNest !! User Verification Mail'):
    """Email a new one-time code. Returns False if it could not be sent."""
    try:
        user = User.objects.get(email=email)
        if not otp_codes.may_send(user):
            logger.warning(f"OTP send limit reached for user {user.pk}")
            return False
        code = otp_codes.new_code()
        sent_count = send_mail(subject, f'Your OTP is {code}', settings.EMAIL_HOST_USER,
                               [email], fail_silently=False)
        if sent_count != 1:
            raise RuntimeError("Email backend did not accept the OTP message")
        otp_codes.store_code(user, code)
        logger.info(f"OTP sent to user {user.pk}")
        return True
    except Exception as e:
        logger.error(f"Error sending OTP email: {e}")
        return False


def resend_otp_via_mail(email):
    return send_otp_via_mail(email, subject='Welcome Again !! User Verification Mail')
