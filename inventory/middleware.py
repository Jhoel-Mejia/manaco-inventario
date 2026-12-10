from django.shortcuts import redirect

from .models import AccountActivation


class AccountActivationMiddleware:
    """Aplica el primer cambio de clave a todas las rutas autenticadas."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        view_name = request.resolver_match.url_name
        request.account_activation = None
        if view_name in {"health", "pwa_manifest", "logout"} or not request.user.is_authenticated:
            return None
        request.account_activation = AccountActivation.objects.filter(user_id=request.user.pk).first()
        if request.account_activation and view_name != "account_password":
            return redirect("account_password")
        return None


class NoStoreAuthenticatedHtmlMiddleware:
    """Evita conservar HTML privado sin interferir con descargas."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (hasattr(request, "user") and request.user.is_authenticated
                and not getattr(response, "streaming", False)
                and response.get("Content-Type", "").lower().startswith("text/html")
                and not response.has_header("Cache-Control")):
            response["Cache-Control"] = "private, no-store"
        return response
