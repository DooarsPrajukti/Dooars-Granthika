from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = 'core'

    def ready(self):
        from core.gdrive_signals import connect_gdrive_backup_signals
        connect_gdrive_backup_signals()
