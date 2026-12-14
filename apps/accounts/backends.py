from django.contrib.auth.backends import BaseBackend
from apps.accounts.services import authenticate_user_credentials, get_client_ip


class TPEMSAuthBackend(BaseBackend):
    """Authenticates TPEMS users by username/enrollment or email against bcrypt/Django hashes."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password:
            return None
        ip = get_client_ip(request)
        browser = request.META.get("HTTP_USER_AGENT") if request else None
        return authenticate_user_credentials(username, password, ip=ip, browser=browser)

    def get_user(self, user_id):
        from apps.accounts.models import User
        try:
            return User.objects.select_related("role", "student").get(pk=user_id)
        except User.DoesNotExist:
            return None
