"""
subscriptions/expiry_sync.py
============================
Backend background scheduler & on-demand runner for checking expired paid
subscriptions and automatically demoting them to the configured ₹0 plan.

Starts automatically on server startup / restart via SubscriptionsConfig.ready(),
running an immediate startup catch-up sweep followed by periodic checks every
EXPIRY_SYNC_INTERVAL_SECONDS seconds.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from django.db import close_old_connections

logger = logging.getLogger("subscriptions")

EXPIRY_SYNC_INTERVAL_SECONDS = 60

_lock = threading.Lock()
_started = False
_sync_thread: threading.Thread | None = None


def run_expiry_sync_now() -> dict[str, int]:
    """Run one complete expiry & ₹0-plan downgrade sweep across all institutions."""
    from subscriptions.models import process_expired_subscriptions

    close_old_connections()
    try:
        stats = process_expired_subscriptions()
        if stats["downgraded"] or stats["missing_free_plan"] or stats["errors"]:
            logger.info(
                "subscription_expiry_sync: checked=%s downgraded=%s missing_free_plan=%s errors=%s",
                stats["checked"],
                stats["downgraded"],
                stats["missing_free_plan"],
                stats["errors"],
            )
        return stats
    finally:
        close_old_connections()


def _expiry_sync_loop() -> None:
    logger.info(
        "subscription_expiry_sync: background worker started (PID %s, interval %ss).",
        os.getpid(),
        EXPIRY_SYNC_INTERVAL_SECONDS,
    )
    # Run an immediate catch-up pass on startup/restart before sleeping
    try:
        run_expiry_sync_now()
    except Exception:
        logger.exception("subscription_expiry_sync: initial startup sweep failed.")

    while True:
        time.sleep(EXPIRY_SYNC_INTERVAL_SECONDS)
        try:
            run_expiry_sync_now()
        except Exception:
            logger.exception("subscription_expiry_sync: unexpected error in background loop.")


def start_expiry_sync() -> None:
    """Launch the subscription expiry daemon thread once per server worker process."""
    global _started, _sync_thread

    with _lock:
        if _started:
            return
        _started = True

    _sync_thread = threading.Thread(
        target=_expiry_sync_loop,
        name="subscription-expiry-sync",
        daemon=True,
    )
    _sync_thread.start()
    logger.info(
        "subscription_expiry_sync: daemon thread '%s' launched (interval=%ss).",
        _sync_thread.name,
        EXPIRY_SYNC_INTERVAL_SECONDS,
    )
