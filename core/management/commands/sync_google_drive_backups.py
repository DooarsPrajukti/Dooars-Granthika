"""
Management command to sync backups to Google Drive for all connected
Library Admins and Portal Members (skipping superusers/staff).
"""

from django.core.management.base import BaseCommand

from core.gdrive_backup import is_drive_backup_eligible, sync_user_backup_to_drive
from core.models import GoogleDriveBackupConnection


class Command(BaseCommand):
    help = "Sync connected Library Admin and Portal Member backups to Google Drive."

    def handle(self, *args, **options):
        conns = GoogleDriveBackupConnection.objects.select_related("user").all()
        synced = failed = skipped = 0
        for conn in conns:
            if not conn.is_connected or not is_drive_backup_eligible(conn.user):
                skipped += 1
                continue
            ok, msg = sync_user_backup_to_drive(conn.user)
            if ok:
                synced += 1
            else:
                failed += 1
                self.stderr.write(f"Failed for {conn.user.username}: {msg}")

        self.stdout.write(
            self.style.SUCCESS(f"Google Drive sync complete: {synced} synced, {failed} failed, {skipped} skipped.")
        )
