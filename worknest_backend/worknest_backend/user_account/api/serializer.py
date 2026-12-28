from django.db.models import Q
from rest_framework import serializers
from Empjob.search import rebuild
from user_account.files import ResumeLinkMixin, check_image, check_resume
from user_account.models import User,Education,Candidate,Employer
from django.contrib.auth.hashers import make_password
from user_account.checks import check_link, password_problem
from .utiliti_mail import  *

class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        exclude = ('password', 'otp')
        
class CandidateSerializer(ResumeLinkMixin, serializers.ModelSerializer):
    profile_pic = serializers.SerializerMethodField()

    class Meta:
        model = Candidate
        fields = '__all__'

    def get_profile_pic(self, obj):
        if obj.profile_pic:
            request = self.context.get('request')
            return request.build_absolute_uri(obj.profile_pic.url) if request else obj.profile_pic.url
        return None



class EmployerSerializer(serializers.ModelSerializer):
    user_full_name = serializers.CharField(source='user.full_name', read_only=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    user_id = serializers.CharField(source='user.id', read_only=True)
    profile_pic = serializers.SerializerMethodField()
    
    class Meta:
        model = Employer
        fields = [
            'profile_pic', 'user_id', 'user_email', 'phone', 'id', 'industry',
            'user_full_name', 'headquarters', 'address', 'about', 'website_link',
            'completed', 'is_verified', 'is_approved_by_admin'  
        ]
    
    def get_profile_pic(self, obj):
        if obj.profile_pic:
            request = self.context.get('request')
            return request.build_absolute_uri(obj.profile_pic.url) if request else obj.profile_pic.url
        return None
class CandidateRegisterSerializer(serializers.ModelSerializer):
    class Meta:
        model=User
        fields=["id","full_name","email","password"]
        extra_kwargs={
            'password':{'write_only':True,
                        'required':True}
        }

    def validate(self, data):
        problem = password_problem(data['password'], User(full_name=data.get('full_name'), email=data.get('email')))
        if problem:
            raise serializers.ValidationError({'password': problem})
        return data

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        instance = self.Meta.model(**validated_data)

        if password is not None:
            instance.set_password(password)
            instance.user_type = "candidate"
            instance.save()  # Save the user first
            
           
                
            return instance
class EmployerRegisterSerializer(CandidateRegisterSerializer):
    
    class Meta(CandidateRegisterSerializer.Meta):
        fields=CandidateRegisterSerializer.Meta.fields

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        instance = self.Meta.model(**validated_data)

        if password is not None:
            instance.set_password(password)
            instance.user_type = "employer"
            instance.save()  # Save the user first
            
           
                
            return instance
        

class OtpVerificationSerializer(serializers.Serializer):
    email=serializers.EmailField()
    otp=serializers.CharField(max_length=6)

class EducationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Education
        fields = ['education', 'college', 'specilization', 'completed', 'mark']

class CandidateProfileSerializer(ResumeLinkMixin, serializers.ModelSerializer):
    def validate_linkedin(self, value):
        return check_link(value)

    def validate_github(self, value):
        return check_link(value)

    def validate_resume(self, value):
        return check_resume(value)

    def validate_profile_pic(self, value):
        return check_image(value)

    
    class Meta:
        model = Candidate
        fields = ['phone','place', 'dob', 'Gender', 'profile_pic', 'skills', 'resume', 'linkedin', 'github']

class EmployerProfileSerializer(serializers.ModelSerializer):
    def validate_website_link(self, value):
        return check_link(value)

    def validate_profile_pic(self, value):
        return check_image(value)

    class Meta:
        model = Employer
        exclude = ('user',)
        read_only_fields = ('is_verified', 'is_approved_by_admin', 'completed')
    
    def update(self, instance, validated_data):
        old_type, new_type = instance.company_type, validated_data.get('company_type')
        if new_type and new_type != old_type:
            # Jobs carry the company's type, so the product-based filter stays right.
            instance.employer_jobs.filter(Q(company_type=old_type) | Q(company_type__isnull=True)).update(
                company_type=new_type)
            rebuild(instance.employer_jobs.all())
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance
