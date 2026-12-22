from types import SimpleNamespace


def site_settings(request):
    """Expose singleton SiteSettings (`site_cfg`) to every template."""
    try:
        from .models import SiteSettings, DEFAULT_FEATURE_ITEMS
        cfg = SiteSettings.get_solo()
        return {
            "site_cfg": cfg,
            "site_features": cfg.get_features_list(),
        }
    except Exception:
        fallback = SimpleNamespace(
            site_name="Dooars Granthika",
            site_tagline="Smart Library Management",
            company_name="Dooars Prajukti",
            app_version="1.0.0",
            footer_description="Smart Library Management System for the modern age.",
            footer_credits="Developed by Kunal Das, Ashim Bakshi, and Arindam Das",
            footer_login_label="Dooars-Granthika Login",
            support_email="dooarsprajukti@gmail.com",
            support_phone="+91-XXXX-XXXXXX",
            office_address="Rajabhatkhawa, Alipurduar\nWest Bengal, India",
            business_hours="Monday – Friday: 9:00 AM – 6:00 PM",
            hero_title="Welcome to Dooars Granthika",
            hero_subtitle=(
                "A smart, intuitive platform designed to simplify and modernize library management."
            ),
            features_title="Why Choose Dooars Granthika?",
            portals_title="Dedicated Portals for Every Role",
            cta_title="Ready to Transform Your Library?",
            cta_subtitle="Join hundreds of libraries already using Dooars Granthika to streamline their operations.",
            cta_button_text="Start Free Trial",
            about_header_title="About Dooars Granthika",
            about_header_subtitle="Transforming library management through innovation and technology",
            about_mission_text="",
            about_story_text="",
            contact_header_title="Get in Touch",
            contact_header_subtitle="We're here to help! Reach out for inquiries, feedback, or support.",
            get_address_lines=lambda: ["Rajabhatkhawa, Alipurduar", "West Bengal, India"],
        )
        return {
            "site_cfg": fallback,
            "site_features": [],
        }


def library_notifications(request):
    """
    Expose Library Admin unread notifications, active pre-booking count, and
    the top 1-line notification banner (`site_notification`) across all library
    admin dashboard pages.
    """
    empty_ctx = {
        "admin_unread_notifications_count": 0,
        "admin_recent_notifications": [],
        "admin_active_prebookings_count": 0,
        "admin_pending_registrations_count": 0,
        "admin_is_academic": True,
    }
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return empty_ctx

    try:
        from django.urls import reverse
        from accounts.models import Library
        from dashboards.models import LibraryNotification
        from portal.models import BookPreBooking

        library = Library.objects.filter(user=user).first()
        if library is None:
            return empty_ctx

        qs = LibraryNotification.objects.filter(library=library).select_related(
            "member", "book", "book_copy", "prebooking", "prebooking__book_copy"
        )
        unread_qs = qs.filter(is_read=False)
        unread_count = unread_qs.count()
        recent = list(qs[:8])
        active_prebookings_count = BookPreBooking.objects.filter(
            library=library,
            status__in=(BookPreBooking.STATUS_PENDING, BookPreBooking.STATUS_READY),
        ).count()

        from members.models import MemberRegistrationRequest
        pending_regs_count = (
            0
            if library.is_academic_institution
            else MemberRegistrationRequest.objects.filter(
                library=library,
                status=MemberRegistrationRequest.STATUS_PENDING_APPROVAL,
            ).count()
        )

        ctx = {
            "admin_unread_notifications_count": unread_count,
            "admin_recent_notifications": recent,
            "admin_active_prebookings_count": active_prebookings_count,
            "admin_pending_registrations_count": pending_regs_count,
            "admin_is_academic": library.is_academic_institution,
        }
        latest_unread = unread_qs.first()
        if latest_unread is not None:
            extra = f" (+{unread_count - 1} more)" if unread_count > 1 else ""
            ctx["site_notification"] = {
                "level": "info",
                "message": f"{latest_unread.title}{extra}",
                "link": reverse("dashboard:notifications"),
                "link_text": "View Notifications →",
            }
        return ctx
    except Exception:
        return empty_ctx
