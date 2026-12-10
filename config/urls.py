from django.urls import include, path
from django.contrib.auth import views as auth_views
from inventory.account_forms import AccountLoginForm

urlpatterns = [
    path("acceso/", auth_views.LoginView.as_view(template_name="registration/login.html",
         authentication_form=AccountLoginForm), name="login"),
    path("salir/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("inventory.urls")),
]
