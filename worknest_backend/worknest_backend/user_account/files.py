"""Uploaded files: what is accepted, and who can open it."""
import os
import re
from urllib.parse import quote

from django.conf import settings
from django.core import signing
from django.http import FileResponse, Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_safe
from django.views.static import serve
from rest_framework import serializers

from .models import Candidate

MAX_SIZE = 5 * 1024 * 1024
IMAGE_FORMATS = ('JPEG', 'PNG', 'WEBP', 'GIF')
PUBLIC_IMAGE = re.compile(r'(profile_pic|profile_pics|company_pic)/[^/\\:]+')
RESUME_SALT = 'candidate-resume'
RESUME_LINK_AGE = 2 * 60 * 60


def check_resume(file):
    if file:
        if file.size > MAX_SIZE:
            raise serializers.ValidationError('The resume must be smaller than 5 MB.')
        start = file.read(1024)
        file.seek(0)
        if not file.name.lower().endswith('.pdf') or b'%PDF-' not in start:
            raise serializers.ValidationError('The resume must be a PDF file.')
    return file


def check_image(file):
    if file:
        if file.size > MAX_SIZE:
            raise serializers.ValidationError('The image must be smaller than 5 MB.')
        if getattr(getattr(file, 'image', None), 'format', None) not in IMAGE_FORMATS:
            raise serializers.ValidationError('The image must be a JPG, PNG, WEBP or GIF file.')
    return file


def resume_link(candidate):
    """A link that works for two hours. Only given to people who may see this candidate."""
    if not candidate.resume:
        return None
    token = signing.dumps([candidate.pk, candidate.resume.name], salt=RESUME_SALT)
    name = quote(os.path.basename(candidate.resume.name))
    return f"{reverse('resume', args=[token])}{name}"


class ResumeLinkMixin(metaclass=serializers.SerializerMetaclass):
    """For serializers that show a candidate: the stored address becomes a private link."""

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if 'resume' in data:
            data['resume'] = resume_link(instance)
        return data


@require_safe
def open_resume(request, token, name=''):
    try:
        candidate_id, stored = signing.loads(token, salt=RESUME_SALT, max_age=RESUME_LINK_AGE)
    except signing.SignatureExpired:
        return HttpResponse('This link has expired. Go back to WorkNest, reload the page and open it again.',
                            status=410, content_type='text/plain')
    except signing.BadSignature:
        raise Http404
    candidate = Candidate.objects.filter(pk=candidate_id, resume=stored).first()
    if not candidate:
        raise Http404
    try:
        file = candidate.resume.open('rb')
    except OSError:
        raise Http404
    is_pdf = stored.lower().endswith('.pdf')
    response = FileResponse(
        file, as_attachment=not is_pdf, filename=os.path.basename(stored),
        content_type='application/pdf' if is_pdf else 'application/octet-stream')
    response['Cache-Control'] = 'private, no-store'
    return response


@require_safe
def public_media(request, path):
    """Profile pictures and logos. Everything else that was uploaded stays private."""
    if not PUBLIC_IMAGE.fullmatch(path):
        raise Http404
    return serve(request, path, document_root=settings.MEDIA_ROOT)
