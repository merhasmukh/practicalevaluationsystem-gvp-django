from apps.core.rbac import get_active_view


class RoleWorkspaceMiddleware:
    """Attach active_view to request for template & view convenience."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.active_view = get_active_view(request)
        return self.get_response(request)
