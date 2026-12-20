import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DB_ENGINE", "sqlite3")
os.environ.setdefault("DG_OFFLINE_MODE", "True")

import django
from django.core.management import call_command

django.setup()

# 1. Auto-run database migrations so customers never have to touch CLI
call_command("migrate", interactive=False, verbosity=1)

# 2. Seed default offline subscription plans if none exist
try:
    from subscriptions.models import Plan
    if not Plan.objects.exists():
        Plan.objects.create(
            name="Offline Free",
            slug="free",
            tier=Plan.TIER_FREE,
            tagline="Local offline library management",
            price=0,
            is_free=True,
            max_members=100000,
            max_books=100000,
            max_book_copies=500000,
            max_staff=100,
            allow_reports=True,
            allow_export=True,
            allow_email_reminders=True,
            allow_custom_branding=True,
            allow_advance_booking=True,
            is_active=True,
        )
        Plan.objects.create(
            name="Offline Pro",
            slug="pro",
            tier=Plan.TIER_PRO,
            tagline="Full offline library suite",
            price=0,
            is_free=False,
            duration_days=36500,
            max_members=100000,
            max_books=100000,
            max_book_copies=500000,
            max_staff=100,
            allow_reports=True,
            allow_export=True,
            allow_email_reminders=True,
            allow_custom_branding=True,
            allow_advance_booking=True,
            is_active=True,
        )
except Exception as exc:
    print(f"[offline-seed] skipped: {exc}", flush=True)

# 3. Start local WSGI server on the port assigned by Electron
port = os.environ.get("DG_PORT", "8000")
call_command("runserver", f"127.0.0.1:{port}", use_reloader=False, verbosity=1)
