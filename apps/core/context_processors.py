from django.conf import settings
from apps.core.rbac import get_active_view


def tpems_context(request):
    user = getattr(request, "user", None)
    role_name = user.role.name if (user and user.is_authenticated and getattr(user, "role", None)) else ""
    active_view = get_active_view(request) if (user and user.is_authenticated) else ""
    return {
        "tpems_role": role_name,
        "tpems_active_view": active_view,
        "enable_google_login": settings.ENABLE_GOOGLE_LOGIN,
    }
