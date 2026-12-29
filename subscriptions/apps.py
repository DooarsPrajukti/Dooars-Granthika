"""subscriptions/apps.py"""

from django.apps import AppConfig


def _is_dev_server() -> bool:
    import sys
    return len(sys.argv) > 1 and sys.argv[1] == "runserver"


class SubscriptionsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name               = "subscriptions"
    verbose_name       = "Subscriptions"

    def ready(self):
        import os
        import sys

        _mgmt_commands = {
            "migrate", "makemigrations", "collectstatic", "shell",
            "test", "check", "inspectdb", "showmigrations",
            "squashmigrations", "flush", "dbshell",
        }
        if len(sys.argv) > 1 and sys.argv[1] in _mgmt_commands:
            return

        if os.environ.get("RUN_MAIN") == "true" or not _is_dev_server():
            from .expiry_sync import start_expiry_sync
            start_expiry_sync()
