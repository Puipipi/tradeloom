from django.urls import path

from .console_views import console
from .people_forms import people_form
from .registrar_setup import setup
from .login_security import settings_page

urlpatterns = [
    path("", console, name="enterprise-console"),
    path("panes/<slug:component>/", console, name="enterprise-console-pane"),
    path("people/accounts/new/", people_form, {"account": True}, name="enterprise-account-add"),
    path("people/accounts/<int:pk>/", people_form, {"account": True}, name="enterprise-account-edit"),
    path("people/groups/new/", people_form, {"account": False}, name="enterprise-group-add"),
    path("people/groups/<int:pk>/", people_form, {"account": False}, name="enterprise-group-edit"),
    path("registrars/", setup, name="enterprise-registrar-setup"),
    path("login-security/", settings_page, name="enterprise-login-security"),
]
