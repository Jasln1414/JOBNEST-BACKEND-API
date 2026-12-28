from django.contrib import admin

from .models import CandidatePlan, CandidateSubscription


@admin.register(CandidatePlan)
class CandidatePlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'price', 'price_usd', 'checks', 'on_sale')


@admin.register(CandidateSubscription)
class CandidateSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('candidate', 'plan', 'status', 'current_period_end', 'cancel_at_period_end', 'on_hold')
    list_filter = ('status', 'on_hold')
    raw_id_fields = ('candidate',)
    # Everything but the hold comes from Stripe.
    readonly_fields = ('plan', 'stripe_customer_id', 'stripe_subscription_id', 'status', 'current_period_end', 'cancel_at_period_end')
