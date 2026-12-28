from django.urls import path

from . import views

urlpatterns = [
    path('skill-check/', views.SkillCheckView.as_view(), name='skill-check'),
    path('plan/', views.PlanView.as_view(), name='candidate-plan'),
    path('plan/checkout/', views.CheckoutView.as_view(), name='candidate-checkout'),
    path('plan/manage/', views.ManagePlanView.as_view(), name='candidate-plan-manage'),
    path('plan/card/', views.ChangeCardView.as_view(), name='candidate-plan-card'),
    path('stripe/webhook/', views.StripeWebhook.as_view(), name='stripe-webhook'),
]
