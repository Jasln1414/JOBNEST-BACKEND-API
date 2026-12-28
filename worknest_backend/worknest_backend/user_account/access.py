"""Who may hold a login, and who may use the site with it."""
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from .models import Candidate, Employer


def may_have_token(user):
    """Checked by /token/ and /token/refresh/: active, and approved when an employer."""
    if user is None or not user.is_active:
        return False
    if user.user_type != 'employer' or user.is_superuser:
        return True
    return Employer.objects.filter(user=user, is_approved_by_admin=True).exists()


class ProfileCompleted(IsAuthenticated):
    """Signed in, and a candidate or employer has filled in their profile. Admins have none."""
    message = 'Please complete your profile first.'

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        user = request.user
        profile = {'candidate': Candidate, 'employer': Employer}.get(user.user_type)
        if user.is_superuser or profile is None:
            return True
        return profile.objects.filter(user=user, completed=True).exists()


def end_logins(user):
    """Sign the user out everywhere, for example after a password reset."""
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token=token) for token in
         OutstandingToken.objects.filter(user=user, blacklistedtoken__isnull=True)], ignore_conflicts=True)


def was_used_before(user):
    """An inactive account that was in use was blocked; it is not a sign-up waiting for its code.

    is_email_verified alone cannot tell: accounts from before that flag was filled have it off.
    """
    return (
        user.is_email_verified
        or OutstandingToken.objects.filter(user=user).exists()
        or Candidate.objects.filter(user=user, completed=True).exists()
        or Employer.objects.filter(user=user, completed=True).exists()
        or Employer.objects.filter(user=user, is_approved_by_admin=True).exists()
    )
