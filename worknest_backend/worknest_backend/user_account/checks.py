"""Rules for what people type into their account and profile."""
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

is_web_address = URLValidator(schemes=['http', 'https'])

EMPLOYER_NEEDS = ('phone', 'headquarters', 'industry', 'company_type', 'address', 'about')
CANDIDATE_NEEDS = ('phone', 'place', 'dob', 'Gender', 'skills')
EDUCATION_NEEDS = ('education', 'specilization', 'college')


def check_link(value):
    """Links are shown to other people, so only real web addresses are kept (never "javascript:...")."""
    value = (value or '').strip()
    if value:
        try:
            is_web_address(value)
        except ValidationError:
            raise serializers.ValidationError('Enter a full web address that starts with https://')
    return value


def password_problem(password, user=None):
    """Why this password is too weak, or None."""
    try:
        validate_password(str(password), user)
    except ValidationError as problem:
        return ' '.join(problem.messages)
    return None


def missing_fields(profile, names):
    names = [name for name in names if not str(getattr(profile, name, None) or '').strip()]
    return [name.replace('specilization', 'specialization').replace('_', ' ').lower() for name in names]
