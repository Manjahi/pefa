from django.contrib.auth.models import Group, User
from core.models import Member
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework.exceptions import AuthenticationFailed

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['username'] = user.username
        token['email'] = user.email
        token['is_staff'] = user.is_staff
        token['role'] = 'admin' if user.is_staff else 'member'

        if hasattr(user, 'member'):
            token['member_number'] = user.member.member_number
            token['first_name'] = user.member.first_name
            token['last_name'] = user.member.last_name
        return token

    def validate(self, attrs):
        data = super().validate(attrs)

        if not self.user.is_active:
            raise AuthenticationFailed("Please verify your email before logging in.", code="user_inactive")

        user_data = {
            "id": self.user.id,
            "username": self.user.username,
            "email": self.user.email,
            "is_staff": self.user.is_staff,
            "role": "admin" if self.user.is_staff else "member"
        }

        if hasattr(self.user, 'member'):
            user_data.update({
                "member_number": self.user.member.member_number,
                "first_name": self.user.member.first_name,
                "last_name": self.user.member.last_name
            })

        data['user'] = user_data
        return data
