from django.apps import AppConfig


def _configure_sqlite_connection(sender, connection, **kwargs):
    """Enable SQLite WAL mode and busy_timeout so reads don't lock on background writes."""
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=20000;")


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.AutoField'
    name = 'core'

    def ready(self):
        from django.db.backends.signals import connection_created
        from core.gdrive_signals import connect_gdrive_backup_signals
        from core.realtime_signals import connect_realtime_model_signals

        connection_created.connect(
            _configure_sqlite_connection,
            dispatch_uid="core_sqlite_wal_pragmas",
        )
        connect_gdrive_backup_signals()
        connect_realtime_model_signals()
