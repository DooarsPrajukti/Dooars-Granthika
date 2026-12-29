# core/models.py

from django.conf import settings
from django.db import models
from django.utils import timezone


class ContactMessage(models.Model):
    """Stores every contact form submission for admin review."""

    SUBJECT_CHOICES = [
        ("general",     "General Inquiry"),
        ("sales",       "Sales & Pricing"),
        ("support",     "Technical Support"),
        ("feature",     "Feature Request"),
        ("bug",         "Report a Bug"),
        ("partnership", "Partnership Opportunity"),
    ]

    name         = models.CharField(max_length=255)
    email        = models.EmailField()
    phone        = models.CharField(max_length=30, blank=True)
    organization = models.CharField(max_length=255, blank=True)
    subject      = models.CharField(max_length=50, choices=SUBJECT_CHOICES)
    message      = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)
    is_read      = models.BooleanField(default=False)

    class Meta:
        ordering            = ["-submitted_at"]
        verbose_name        = "Contact Message"
        verbose_name_plural = "Contact Messages"

    def __str__(self):
        return f"{self.name} — {self.get_subject_display()} ({self.submitted_at:%d %b %Y})"


class OTPVerification(models.Model):
    """
    Stores one-time passcodes for passwordless registration and login.
    Structured around delivery channels (currently email; extensible to SMS/WhatsApp).
    """

    CHANNEL_EMAIL    = "email"
    CHANNEL_SMS      = "sms"
    CHANNEL_WHATSAPP = "whatsapp"
    CHANNEL_CHOICES = [
        (CHANNEL_EMAIL,    "Email"),
        (CHANNEL_SMS,      "SMS"),
        (CHANNEL_WHATSAPP, "WhatsApp"),
    ]

    PURPOSE_LOGIN            = "login"
    PURPOSE_REGISTER         = "register"
    PURPOSE_CLASSROOM_DELETE = "classroom_delete"
    PURPOSE_CHOICES = [
        (PURPOSE_LOGIN,            "Login"),
        (PURPOSE_REGISTER,         "Registration"),
        (PURPOSE_CLASSROOM_DELETE, "Classroom Deletion"),
    ]

    SCOPE_SUPERUSER = "superuser"
    SCOPE_STAFF     = "staff"
    SCOPE_LIBRARY   = "library"
    SCOPE_PORTAL    = "portal"
    SCOPE_CHOICES = [
        (SCOPE_SUPERUSER, "Superuser"),
        (SCOPE_STAFF,     "Company Staff"),
        (SCOPE_LIBRARY,   "Library Admin"),
        (SCOPE_PORTAL,    "Member Portal"),
    ]

    scope           = models.CharField(max_length=20, choices=SCOPE_CHOICES, db_index=True)
    purpose         = models.CharField(max_length=20, choices=PURPOSE_CHOICES, db_index=True)
    channel         = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default=CHANNEL_EMAIL)
    identifier      = models.CharField(max_length=255, db_index=True)
    recipient_email = models.EmailField(blank=True)
    recipient_phone = models.CharField(max_length=30, blank=True)
    user            = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="otp_verifications",
    )
    code_salt    = models.CharField(max_length=32)
    code_hash    = models.CharField(max_length=64)
    expires_at   = models.DateTimeField(db_index=True)
    attempts     = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    is_used      = models.BooleanField(default=False)
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["scope", "purpose", "identifier", "is_used"]),
        ]

    def __str__(self):
        return f"OTP({self.scope}/{self.purpose}) -> {self.recipient_email or self.recipient_phone}"

    @property
    def is_expired(self):
        return timezone.now() > self.expires_at


class EmailDelivery(models.Model):
    """Persisted email outbox entry with delivery state and bounded retries."""

    STATUS_PENDING = "pending"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_SENDING, "Sending"),
        (STATUS_SENT, "Sent"),
        (STATUS_FAILED, "Failed"),
    ]

    template_key = models.CharField(max_length=80, db_index=True)
    dedupe_key = models.CharField(max_length=160, unique=True, null=True, blank=True)
    recipient = models.EmailField(db_index=True)
    subject = models.CharField(max_length=255)
    plain_message = models.TextField(blank=True)
    html_message = models.TextField(blank=True)
    attachments = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    last_error = models.TextField(blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "next_retry_at"], name="core_emaild_status_cdda7c_idx")]

    def __str__(self):
        return f"{self.template_key}: {self.recipient} ({self.status})"


DEFAULT_FEATURE_ITEMS = [
    {
        "icon": "🎯",
        "title": "All-in-One Platform",
        "description": "Manage issuing, returns, student records, payments, and certificates in one unified system.",
    },
    {
        "icon": "⚡",
        "title": "Time-Saving Tools",
        "description": "Bulk upload student/book data using Excel templates—ideal for educational institutions.",
    },
    {
        "icon": "📊",
        "title": "Smart Record Management",
        "description": "Track book statuses, renewal history, fines, and transactions with precision and ease.",
    },
    {
        "icon": "🎨",
        "title": "Simple & Intuitive UI",
        "description": "Clean, modern interface with button-driven actions for quick navigation and efficiency.",
    },
    {
        "icon": "🔍",
        "title": "Real-Time Search & Exports",
        "description": "Locate records instantly and export data for comprehensive reports or secure backups.",
    },
    {
        "icon": "🔒",
        "title": "Secure & Robust",
        "description": "With authentication, fine tracking, and error handling, your library data stays protected.",
    },
]


class SiteSettings(models.Model):
    """
    Singleton platform branding, version, logo, and editable page sections.
    Controlled exclusively by the Main Admin (Superuser).
    """

    # Brand & App Version
    site_name          = models.CharField(max_length=120, default="Dooars Granthika")
    site_tagline       = models.CharField(max_length=160, default="Smart Library Management")
    company_name       = models.CharField(max_length=120, default="Dooars Prajukti")
    app_version        = models.CharField(max_length=40, default="1.0.0")
    site_logo          = models.BinaryField(blank=True, null=True)
    site_logo_mime     = models.CharField(max_length=50, blank=True, default="")
    footer_description = models.TextField(default="Smart Library Management System for the modern age.")
    footer_credits     = models.CharField(max_length=255, default="Developed by Kunal Das, Ashim Bakshi, and Arindam Das")
    footer_login_label = models.CharField(max_length=80, default="Dooars-Granthika Login")

    # Contact Info
    support_email  = models.EmailField(default="dooarsprajukti@gmail.com")
    support_phone  = models.CharField(max_length=50, default="+91-XXXX-XXXXXX")
    office_address = models.TextField(default="Rajabhatkhawa, Alipurduar\nWest Bengal, India")
    business_hours = models.CharField(max_length=255, default="Monday – Friday: 9:00 AM – 6:00 PM")

    # Home Page Sections
    hero_title      = models.CharField(max_length=200, default="Welcome to Dooars Granthika")
    hero_subtitle   = models.TextField(
        default=(
            "A smart, intuitive platform designed to simplify and modernize library management. "
            "From tracking books and managing student records to generating clearance certificates, "
            "Dooars Granthika brings every essential library task into one streamlined system."
        )
    )
    features_title  = models.CharField(max_length=200, default="Why Choose Dooars Granthika?")
    features_items  = models.JSONField(default=list, blank=True)
    portals_title   = models.CharField(max_length=200, default="Dedicated Portals for Every Role")
    cta_title       = models.CharField(max_length=200, default="Ready to Transform Your Library?")
    cta_subtitle    = models.TextField(default="Join hundreds of libraries already using Dooars Granthika to streamline their operations.")
    cta_button_text = models.CharField(max_length=80, default="Start Free Trial")

    # About & Contact Page Sections
    about_header_title      = models.CharField(max_length=200, default="About Dooars Granthika")
    about_header_subtitle   = models.CharField(max_length=255, default="Transforming library management through innovation and technology")
    about_mission_text      = models.TextField(blank=True, default="")
    about_story_text        = models.TextField(blank=True, default="")
    contact_header_title    = models.CharField(max_length=200, default="Get in Touch")
    contact_header_subtitle = models.CharField(max_length=255, default="We're here to help! Reach out for inquiries, feedback, or support.")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Site Settings"
        verbose_name_plural = "Site Settings"

    def __str__(self):
        return f"{self.site_name} (v{self.app_version})"

    @classmethod
    def get_solo(cls):
        obj = cls.objects.order_by("pk").first()
        if obj is None:
            obj = cls.objects.create(features_items=list(DEFAULT_FEATURE_ITEMS))
        return obj

    def get_features_list(self):
        if isinstance(self.features_items, list) and self.features_items:
            return self.features_items
        return list(DEFAULT_FEATURE_ITEMS)

    def get_address_lines(self):
        return [line.strip() for line in (self.office_address or "").splitlines() if line.strip()]


def _drive_fernet():
    """Return a Fernet instance for encrypting Google Drive OAuth tokens at rest."""
    import base64
    import hashlib
    from cryptography.fernet import Fernet

    key = getattr(settings, "FERNET_KEY", None)
    if not key:
        raw = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(raw)
    if isinstance(key, str):
        key = key.encode("utf-8")
    return Fernet(key)


class GoogleDriveBackupConnection(models.Model):
    """
    Stores per-user Google Drive OAuth2 credentials and backup folder state
    for Library Admins, Students, Teachers, and General Members.
    (Superusers and Company Staff are explicitly excluded.)
    """

    SYNC_IDLE    = "idle"
    SYNC_SUCCESS = "success"
    SYNC_FAILED  = "failed"

    SYNC_STATUS_CHOICES = [
        (SYNC_IDLE,    "Idle"),
        (SYNC_SUCCESS, "Success"),
        (SYNC_FAILED,  "Failed"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="gdrive_backup",
    )
    google_email      = models.EmailField(blank=True)
    _access_token_enc = models.TextField(blank=True, db_column="access_token_enc")
    _refresh_token_enc = models.TextField(blank=True, db_column="refresh_token_enc")
    token_expires_at  = models.DateTimeField(null=True, blank=True)

    drive_folder_id   = models.CharField(max_length=255, blank=True)
    drive_folder_name = models.CharField(max_length=255, blank=True)

    auto_sync_enabled = models.BooleanField(default=True)
    last_synced_at    = models.DateTimeField(null=True, blank=True)
    last_sync_status  = models.CharField(max_length=20, choices=SYNC_STATUS_CHOICES, default=SYNC_IDLE)
    last_sync_message = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Google Drive Backup Connection"
        verbose_name_plural = "Google Drive Backup Connections"

    @property
    def access_token(self) -> str:
        if not self._access_token_enc:
            return ""
        try:
            return _drive_fernet().decrypt(self._access_token_enc.encode("utf-8")).decode("utf-8")
        except Exception:
            return ""

    @access_token.setter
    def access_token(self, plaintext: str) -> None:
        if plaintext:
            self._access_token_enc = _drive_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")
        else:
            self._access_token_enc = ""

    @property
    def refresh_token(self) -> str:
        if not self._refresh_token_enc:
            return ""
        try:
            return _drive_fernet().decrypt(self._refresh_token_enc.encode("utf-8")).decode("utf-8")
        except Exception:
            return ""

    @refresh_token.setter
    def refresh_token(self, plaintext: str) -> None:
        if plaintext:
            self._refresh_token_enc = _drive_fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")
        else:
            self._refresh_token_enc = ""

    @property
    def is_connected(self) -> bool:
        return bool(self._refresh_token_enc or self._access_token_enc)

    def __str__(self):
        return f"DriveBackup({self.user.username} -> {self.drive_folder_name or 'unassigned'})"


class SystemErrorLog(models.Model):
    """Centralized, sensitive-data-sanitized application error log."""

    SEVERITY_CRITICAL = "critical"
    SEVERITY_HIGH     = "high"
    SEVERITY_MEDIUM   = "medium"
    SEVERITY_LOW      = "low"
    SEVERITY_CHOICES = [
        (SEVERITY_CRITICAL, "Critical"),
        (SEVERITY_HIGH,     "High"),
        (SEVERITY_MEDIUM,   "Medium"),
        (SEVERITY_LOW,      "Low"),
    ]

    STATUS_NEW           = "new"
    STATUS_INVESTIGATING = "investigating"
    STATUS_RESOLVED      = "resolved"
    STATUS_IGNORED       = "ignored"
    STATUS_CHOICES = [
        (STATUS_NEW,           "New"),
        (STATUS_INVESTIGATING, "Investigating"),
        (STATUS_RESOLVED,      "Resolved"),
        (STATUS_IGNORED,       "Ignored"),
    ]

    error_id       = models.CharField(max_length=40, unique=True, db_index=True)
    status_code    = models.PositiveIntegerField(default=500, db_index=True)
    error_type     = models.CharField(max_length=160, db_index=True)
    message        = models.TextField(blank=True)
    module         = models.CharField(max_length=80, blank=True, db_index=True)
    request_method = models.CharField(max_length=16, blank=True)
    url            = models.CharField(max_length=500, blank=True)
    request_id     = models.CharField(max_length=64, blank=True, db_index=True)
    correlation_id = models.CharField(max_length=64, blank=True, db_index=True)

    library        = models.ForeignKey(
        "accounts.Library",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="system_error_logs",
    )
    user           = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="system_error_logs",
    )

    stack_trace    = models.TextField(blank=True)
    request_meta   = models.JSONField(default=dict, blank=True)
    environment    = models.CharField(max_length=32, default="production")
    severity       = models.CharField(
        max_length=20,
        choices=SEVERITY_CHOICES,
        default=SEVERITY_MEDIUM,
        db_index=True,
    )
    status         = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_NEW,
        db_index=True,
    )
    resolution_notes = models.TextField(blank=True)
    resolved_by      = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_system_error_logs",
    )
    resolved_at    = models.DateTimeField(null=True, blank=True)
    created_at     = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at     = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "System Error Log"
        verbose_name_plural = "System Error Logs"
        indexes = [
            models.Index(fields=["status_code", "created_at"]),
            models.Index(fields=["severity", "status"]),
            models.Index(fields=["module", "created_at"]),
        ]

    def __str__(self):
        return f"{self.error_id} [{self.status_code}] {self.error_type}"
