from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.hashers import check_password
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .forms import OwnPasswordChangeForm
from .models import AccountActivation


class AccountLoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if AccountActivation.objects.filter(user=user, expires_at__lte=timezone.now()).exists():
            raise self.get_invalid_login_error()


class AccountAssignmentForm(forms.Form):
    username = forms.CharField(label="Usuario", max_length=150,
                               widget=forms.TextInput(attrs={"autocapitalize": "none", "spellcheck": "false"}))
    role = forms.ChoiceField(label="Rol en este almacén")

    def __init__(self, *args, roles, prefix=None, **kwargs):
        super().__init__(*args, prefix=prefix, **kwargs)
        self.fields["role"].choices = [(role.value, role.label) for role in roles]


class AccountCreationForm(AccountAssignmentForm):
    username = forms.RegexField(
        label="Usuario", max_length=150, regex=r"\A[a-zA-Z0-9][a-zA-Z0-9._-]*\Z",
        help_text="Usa letras sin acentos, números, puntos, guiones o guiones bajos.",
        error_messages={"invalid": "Escribe un nombre de usuario válido."},
        widget=forms.TextInput(attrs={"autocapitalize": "none", "spellcheck": "false"}),
    )
    first_name = forms.CharField(label="Nombres", max_length=150)
    last_name = forms.CharField(label="Apellidos", max_length=150, required=False)
    field_order = ["username", "first_name", "last_name", "role"]

    def clean_username(self):
        return self.cleaned_data["username"].lower()


class AccountPasswordForm(OwnPasswordChangeForm):
    def __init__(self, *args, temporary, **kwargs):
        super().__init__(*args, **kwargs)
        self.temporary = temporary
        self.fields["new_password2"].help_text = "Repite la contraseña nueva."
        if temporary:
            self.fields["old_password"].label = "Clave temporal"

    @sensitive_variables("old_password")
    def clean_old_password(self):
        old_password = self.cleaned_data["old_password"]
        if not check_password(old_password, self.user.password):
            raise forms.ValidationError(self.error_messages["password_incorrect"], code="password_incorrect")
        return old_password

    def clean(self):
        data = super().clean()
        if self.temporary and data.get("new_password1") and data.get("new_password1") == data.get("old_password"):
            self.add_error("new_password1", "Elige una contraseña distinta de la clave temporal.")
        return data
