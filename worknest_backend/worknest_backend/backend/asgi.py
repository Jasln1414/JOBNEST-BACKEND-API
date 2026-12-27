import os
from django.core.asgi import get_asgi_application


os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')


import django
django.setup()
from channels.routing import ProtocolTypeRouter, URLRouter
from chat.auth import JWTAuthMiddleware
from chat.route import websocket_urlpatterns

application = ProtocolTypeRouter({
    "http": get_asgi_application(),
    "websocket": JWTAuthMiddleware(
        URLRouter(websocket_urlpatterns)
    )
})