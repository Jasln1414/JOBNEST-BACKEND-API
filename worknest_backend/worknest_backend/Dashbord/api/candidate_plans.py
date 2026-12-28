"""The admin adds, changes and removes the plans that candidates can buy."""
from django.db.models import ProtectedError
from rest_framework import generics, serializers, status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response

from careers.models import CandidatePlan


class CandidatePlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = CandidatePlan
        fields = ['id', 'name', 'description', 'price', 'price_usd', 'checks', 'on_sale']

    def validate_name(self, value):
        others = CandidatePlan.objects.exclude(pk=self.instance.pk if self.instance else None)
        if value.lower() == 'free' or others.filter(name__iexact=value).exists():
            raise serializers.ValidationError('There is already a plan with this name.')
        return value

    def validate_price(self, value):
        if value < 50:
            raise serializers.ValidationError('The rupee price must be at least \u20b950.')  # Stripe refuses less
        return round(value, 2)

    def validate_price_usd(self, value):
        if value is not None and value < 0.5:
            raise serializers.ValidationError('The dollar price must be at least $0.50.')
        return value if value is None else round(value, 2)

    def validate_checks(self, value):
        if value < 1:
            raise serializers.ValidationError('Enter at least 1 resume check.')
        return value


class CandidatePlansView(generics.ListCreateAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = CandidatePlanSerializer
    queryset = CandidatePlan.objects.all()
    pagination_class = None


class CandidatePlanView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = CandidatePlanSerializer
    queryset = CandidatePlan.objects.all()

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            return Response({'error': 'Candidates have or had this plan, so it cannot be deleted. Edit it and take it off sale instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
