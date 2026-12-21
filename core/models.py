# core/models.py

from django.conf import settings
from django.db import models
from django.utils import timezone


class ContactMessage(models.Model):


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

    PURPOSE_LOGIN    = "login"
    PURPOSE_REGISTER = "register"
    PURPOSE_CHOICES = [
        (PURPOSE_LOGIN,    "Login"),
        (PURPOSE_REGISTER, "Registration"),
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