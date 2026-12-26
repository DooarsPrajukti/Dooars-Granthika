from django.apps import AppConfig


class PortalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "portal"
    verbose_name = "Student, Teacher & Member Portals"

    def ready(self):
        from .signals import connect_clearance_signals
        connect_clearance_signals()
