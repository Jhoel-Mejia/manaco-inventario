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
