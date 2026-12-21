import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django
from django.core.management import call_command

django.setup()

port = os.environ.get("DG_PORT", "8000")
call_command("runserver", f"127.0.0.1:{port}", use_reloader=False, verbosity=1)
