from functools import wraps
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect

DEFAULT_ROLE_PERMISSIONS: dict[str, set[str]] = {
    "Administrator": {"admin.access", "faculty.access", "student.access"},
    "Faculty": {"faculty.access"},
    "Student": {"student.access"},
    "External Examiner": {"faculty.access"},
    "Coordinator": {"admin.access", "faculty.access"},
}


def has_permission(user, permission_code: str) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    role = getattr(user, "role", None)
    if not role:
        return False
    if role.name == "Administrator":
        return True
    if permission_code in DEFAULT_ROLE_PERMISSIONS.get(role.name, set()):
        return True
    return role.role_permissions.filter(permission__code=permission_code).exists()


def get_active_view(request) -> str:
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not getattr(user, "role", None):
        return ""
    role_name = user.role.name
    if role_name == "Administrator":
        view = request.session.get("active_view", "Administrator")
        return view if view in ("Administrator", "Faculty") else "Administrator"
    return role_name


def is_external_examiner(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "role", None)
        and user.role.name == "External Examiner"
    )


def role_required(*allowed_roles: str):
    """Decorator checking user.role.name (or Administrator active view)."""
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            role_name = request.user.role.name if getattr(request.user, "role", None) else ""
            if role_name in allowed_roles:
                return view_func(request, *args, **kwargs)
            messages.error(request, "You do not have permission to access this page.")
            return HttpResponseForbidden("You do not have permission to access this page.")
        return _wrapped
    return decorator


def permission_required(permission_code: str):
    """Decorator checking RBAC permission code."""
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if has_permission(request.user, permission_code):
                return view_func(request, *args, **kwargs)
            messages.error(request, "You do not have permission to access this workspace.")
            return redirect("dashboard:home")
        return _wrapped
    return decorator
