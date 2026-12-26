"""Resolve tenant/platform Razorpay credentials with Test Mode enforcement."""

import hashlib
import hmac
from dataclasses import dataclass

from django.conf import settings


def is_razorpay_test_mode() -> bool:
    """Return True when platform payments must run strictly in Razorpay Test Mode."""
    raw = getattr(settings, "RAZORPAY_TEST_MODE", True)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class RazorpayCredentials:
    key_id: str = ""
    key_secret: str = ""
    webhook_secret: str = ""
    source: str = "unconfigured"
    error_code: str = ""

    @property
    def is_test_mode(self) -> bool:
        return bool(self.key_id.startswith("rzp_test_") and self.key_secret)

    @property
    def is_live_key(self) -> bool:
        return bool(self.key_id.startswith("rzp_live_"))

    def is_configured(self) -> bool:
        # Restrict payments to Razorpay Test Mode unless explicitly changed.
        if is_razorpay_test_mode():
            return self.is_test_mode
        return bool(self.key_id and self.key_secret)


def get_razorpay_credentials(library=None, *, platform_only: bool = False) -> RazorpayCredentials:
    """Prefer explicitly configured library credentials; otherwise use platform ENV.

    - Pass ``platform_only=True`` for SaaS subscription billing paid to the platform.
    - For library collections (fines, self-registration, renewals), prefer complete
      active ``library.payment_settings`` and fall back to platform ENV.
    - A configured live key (``rzp_live_...``) is blocked while Test Mode is active.
    """
    if library is not None and not platform_only:
        try:
            stored = library.payment_settings
            if stored.is_configured():
                lib_key = (stored.key_id or "").strip()
                if is_razorpay_test_mode() and lib_key.startswith("rzp_live_"):
                    return RazorpayCredentials(
                        key_id=lib_key,
                        key_secret=stored.key_secret,
                        webhook_secret=(stored.webhook_secret or "").strip(),
                        source="library",
                        error_code="live_key_blocked",
                    )
                return RazorpayCredentials(
                    key_id=lib_key,
                    key_secret=stored.key_secret,
                    webhook_secret=(stored.webhook_secret or "").strip(),
                    source="library",
                )
        except Exception:
            pass

    key_id = (getattr(settings, "RAZORPAY_KEY_ID", "") or "").strip()
    key_secret = (getattr(settings, "RAZORPAY_KEY_SECRET", "") or "").strip()
    webhook_secret = (getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "") or "").strip()
    if key_id and key_secret:
        if is_razorpay_test_mode() and key_id.startswith("rzp_live_"):
            return RazorpayCredentials(
                key_id=key_id,
                key_secret=key_secret,
                webhook_secret=webhook_secret,
                source="environment",
                error_code="live_key_blocked",
            )
        return RazorpayCredentials(key_id, key_secret, webhook_secret, "environment")
    return RazorpayCredentials(error_code="unconfigured")


def verify_razorpay_webhook_signature(raw_body: bytes, signature: str, webhook_secret: str) -> bool:
    """Verify Razorpay webhook signature using ONLY the dedicated webhook secret."""
    secret = (webhook_secret or "").strip()
    sig = (signature or "").strip()
    if not secret or not sig or not raw_body:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
