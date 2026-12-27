from django.urls import path
from . import views
from dashboards.views import admin_dashboard

app_name = "accounts"

urlpatterns = [
    # ── Authentication ──────────────────────────────────────────
    path("sign_in/",          views.view_signin,              name="signin"),
    path("sign_in/",          views.view_signin,              name="sign_in"),   # alias used by superuser views
    path("select-library/",   views.view_select_library,      name="select_library"),
    path("select-library/logo/<int:library_id>/", views.view_select_library_logo, name="select_library_logo"),
    path("admin_login/",      views.view_admin_signin,        name="admin_signin"),
    path("sign_up/",          views.register_library,         name="signup"),
    path("forget_password/",  views.view_forget_password,     name="forgetpassword"),
    path("reset_password/<uidb64>/<token>/", views.view_password_reset_confirm, name="password_reset_confirm"),
    path("sign_out/",         views.view_logout,              name="signout"),
    path("sign_out/",         views.view_logout,              name="sign_out"),  # alias used by superuser base template

    # ── Library portal ──────────────────────────────────────────
    path("admin_dashboard/",  admin_dashboard,                name="admin_dashboard"),
    path("settings/",         views.settings_view,            name="settings"),

    # ── First-time library setup (onboarding) ──────────────────
    path("library_setup/",    views.library_setup_view,       name="library_setup"),

    # ── AJAX: regenerate library code ─────────────────────────
    path("library_setup/regen_code/", views.regenerate_library_code, name="regen_code"),
]