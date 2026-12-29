from django.apps import AppConfig


class BooksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name               = "books"
    verbose_name       = "Library Books"

    def ready(self):
        from .signals import connect_book_signals
        connect_book_signals()