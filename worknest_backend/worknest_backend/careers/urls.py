from django.urls import path

from . import views

urlpatterns = [
    path('skill-check/', views.SkillCheckView.as_view(), name='skill-check'),
    path('plan/', views.PlanView.as_view(), name='candidate-plan'),
    path('plan/checkout/', views.CheckoutView.as_view(), name='candidate-checkout'),
    path('plan/portal/', views.PortalView.as_view(), name='candidate-portal'),
    path('stripe/webhook/', views.StripeWebhook.as_view(), name='stripe-webhook'),
]
