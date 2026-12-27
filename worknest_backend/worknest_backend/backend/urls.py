from django.contrib import admin
from django.urls import path, include, re_path
from django.views.static import serve
from django.conf import settings
from django.http import JsonResponse
from Empjob.api.views import csrf_token_view
from user_account.api.views import get_csrf_token
from user_account.files import public_media
from user_account.limits import admin_site_login
from chat.api.views import *

def health_check(request):
    return JsonResponse({
        "status": "ok",
        "service": "WorkNest Job Portal API",
        "version": "1.0.0",
        "endpoints": {
            "account": "/api/account/",
            "jobs": "/api/empjob/",
            "dashboard": "/dashboard/",
            "chat": "/chat/",
            "payment": "/api/payment/",
            "interview": "/api/interview/"
        }
    })

# Define the base URL patterns
urlpatterns = [
    path('', health_check, name='health_check_root'),
    path('health/', health_check, name='health_check'),
    path('admin/login/', admin_site_login),
    path('admin/', admin.site.urls),
    path('get-csrf-token/', get_csrf_token, name='test_csrf'),
    path('api/account/', include("user_account.api.urls")), 
    path('api/empjob/', include("Empjob.api.urls")),
    path('dashboard/', include("Dashbord.api.urls")),
    path('csrf/', csrf_token_view, name='csrf_token'),
    path('chat/', include("chat.api.urls")),  
   path('api/payment/',include("payment.urls")),
    path('api/careers/', include('careers.urls')),
   path('api/interview/',include("Interview.api.urls")),

    path('media/<path:path>', public_media, name='media'),
]
if not settings.DEBUG:  # with DEBUG on, the development server does this
    urlpatterns.append(re_path(r'^static/(?P<path>.*)$', serve, {'document_root': settings.STATIC_ROOT}))
