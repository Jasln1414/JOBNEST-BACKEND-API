"""JWT authentication for WebSockets.

Browsers cannot set headers on a WebSocket, so the access token is sent as a
subprotocol, which keeps it out of URLs and access logs:

    new WebSocket(url, ['access_token', accessToken])
"""
from channels.db import database_sync_to_async
from django.contrib.auth.models import AnonymousUser
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken

SUBPROTOCOL = 'access_token'


@database_sync_to_async
def get_user(raw_token):
    auth = JWTAuthentication()
    try:
        # Also refuses inactive (blocked) users.
        return auth.get_user(auth.get_validated_token(raw_token.encode()))
    except (InvalidToken, AuthenticationFailed):
        return AnonymousUser()


class JWTAuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        protocols = scope.get('subprotocols') or []
        user = AnonymousUser()
        if len(protocols) == 2 and protocols[0] == SUBPROTOCOL:
            user = await get_user(protocols[1])
        return await self.app({**scope, 'user': user}, receive, send)
