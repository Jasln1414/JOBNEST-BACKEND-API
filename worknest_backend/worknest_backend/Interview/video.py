"""Access to the ZegoCloud video room of an interview.

The server secret stays here; the browser only gets a short-lived token.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from django.conf import settings

TOKEN_SECONDS = 2 * 60 * 60


def is_configured():
    return bool(settings.ZEGO_APP_ID) and len(settings.ZEGO_SERVER_SECRET) == 32


def room_id(interview):
    """The same room every time, with a name outsiders cannot work out."""
    key = f'interview-room:{interview.id}'
    digest = hmac.new(settings.SECRET_KEY.encode(), key.encode(), hashlib.sha256)
    return f'interview-{interview.id}-{digest.hexdigest()[:16]}'


def create_token(user_id):
    """ZegoCloud "token04": AES-CBC encrypted JSON with a small binary header."""
    now = int(time.time())
    expire = now + TOKEN_SECONDS
    body = json.dumps({
        'app_id': settings.ZEGO_APP_ID, 'user_id': user_id,
        'nonce': secrets.randbelow(2 ** 31), 'ctime': now, 'expire': expire, 'payload': '',
    }).encode()
    iv = base64.b16encode(os.urandom(8))
    padder = padding.PKCS7(128).padder()
    cipher = Cipher(algorithms.AES(settings.ZEGO_SERVER_SECRET.encode()), modes.CBC(iv)).encryptor()
    encrypted = cipher.update(padder.update(body) + padder.finalize()) + cipher.finalize()
    packed = (struct.pack('>qH', expire, len(iv)) + iv
              + struct.pack('>H', len(encrypted)) + encrypted)
    return '04' + base64.b64encode(packed).decode()
