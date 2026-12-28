"""Plans of single users for the admin: who has one, giving a month without a payment, and ending it."""
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView
import stripe

from careers import billing
from careers.models import CandidatePlan, CandidateSubscription
from payment import services
from payment.models import EmployerSubscription, SubscriptionPlan
from user_account.models import Candidate, Employer


def employer_plan(plan):
    return {
        'type': 'employer', 'id': plan.employer_id, 'name': plan.employer.user.full_name,
        'plan': plan.plan.get_name_display(), 'given': plan.payment_id is None, 'ends': plan.end_date,
        'on_hold': plan.status == 'restricted',
        'running': plan.status in ('active', 'restricted') and plan.end_date > timezone.now(),
        'renews': False, 'jobs_used': plan.subscribed_job,
        'job_limit': 'Unlimited' if plan.job_limit == services.UNLIMITED else plan.job_limit,
    }


def candidate_plan(plan):
    # Once a month is over we no longer know whether it was paid or given.
    given = None if plan.status == plan.EXPIRED else plan.status == plan.GIVEN
    return {
        'type': 'candidate', 'id': plan.candidate_id, 'name': plan.candidate.user.full_name,
        'plan': str(plan.plan or 'Plan'), 'given': given, 'ends': plan.current_period_end, 'on_hold': plan.on_hold,
        'running': plan.is_pro, 'renews': plan.is_pro and plan.status in plan.ACTIVE and not plan.cancel_at_period_end,
    }


class UserPlansView(APIView):
    """Everyone who has a plan now, the first to end on top."""
    permission_classes = [IsAdminUser]

    def get(self, request):
        employers = services.running_subscriptions(('active', 'restricted')).select_related('employer__user', 'plan')
        candidates = CandidateSubscription.objects.filter(
            status__in=(*CandidateSubscription.ACTIVE, *CandidateSubscription.ONE_MONTH)).select_related('candidate__user', 'plan')
        rows = [employer_plan(plan) for plan in employers] + [candidate_plan(plan) for plan in candidates if plan.is_pro]
        return Response(sorted(rows, key=lambda row: (row['ends'] is None, row['ends'])))


class UserPlanView(APIView):
    """The plan of one user. POST {action: give, plan_id} or {action: end}."""
    permission_classes = [IsAdminUser]

    def user_of(self, kind, id):
        return get_object_or_404(Candidate if kind == 'candidate' else Employer, id=id)

    def answer(self, kind, user):
        if kind == 'candidate':
            plan = CandidateSubscription.objects.filter(candidate=user).exclude(status='').first()
            return Response({'current': candidate_plan(plan) if plan else None, 'choices': [{'id': item.id, 'name': item.name} for item in CandidatePlan.objects.all()]})
        plans = EmployerSubscription.objects.filter(employer=user).exclude(status='pending').select_related('employer__user', 'plan')
        plan = plans.filter(status__in=('active', 'restricted'), end_date__gt=timezone.now()).order_by('-end_date').first() \
            or plans.order_by('-end_date', '-id').first()
        return Response({
            'current': employer_plan(plan) if plan else None,
            'choices': [{'id': item.id, 'name': item.get_name_display()} for item in SubscriptionPlan.objects.order_by('price')],
        })

    def get(self, request, kind, id):
        return self.answer(kind, self.user_of(kind, id))

    def post(self, request, kind, id):
        user, action = self.user_of(kind, id), request.data.get('action')
        try:
            if action == 'give':
                plan_id = str(request.data.get('plan_id'))
                plans = CandidatePlan if kind == 'candidate' else SubscriptionPlan
                plan = plans.objects.filter(id=plan_id).first() if plan_id.isdigit() else None
                if not plan:
                    return Response({'error': 'Please choose a plan.'}, status=status.HTTP_400_BAD_REQUEST)
                (billing if kind == 'candidate' else services).give_plan(user, plan)
            elif action == 'end' and kind == 'employer':
                services.end_plan(user)
            elif action == 'end':
                # A paid month is what Stripe says it is: a refund there ends it.
                if not CandidateSubscription.objects.filter(candidate=user, status=CandidateSubscription.GIVEN).update(
                        status=CandidateSubscription.EXPIRED, current_period_end=timezone.now()):
                    return Response({'error': 'This month was paid. To end it, refund the payment in Stripe.'},
                                    status=status.HTTP_409_CONFLICT)
            else:
                return Response({'error': 'Unknown action.'}, status=status.HTTP_400_BAD_REQUEST)
        except services.StillRunning:
            return Response({'error': 'This user still has a plan. A new one can be added when it has ended.'},
                            status=status.HTTP_409_CONFLICT)
        except stripe.StripeError:
            return Response({'error': 'Stripe could not be asked about the current plan. Please try again later.'},
                            status=status.HTTP_502_BAD_GATEWAY)
        return self.answer(kind, user)
