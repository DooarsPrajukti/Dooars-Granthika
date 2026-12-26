import base64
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
        "admin_library_name": "",
        "admin_user_initials": "AD",
        "library_logo_b64": "",
        "admin_feature_access": {},
        "admin_has_active_subscription": True,
        "portal_feature_access": {},
    }
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return empty_ctx

    try:
        from django.urls import reverse
        from accounts.models import Library
        from dashboards.models import LibraryNotification
        from portal.models import BookPreBooking

        portal_feature_access = {}
        try:
            member = user.member_profile
            library = member.owner.library
            role_features = {
                "student": ["student_dashboard", "student_book_catalog", "student_borrowed_books", "student_prebooking", "student_book_requests", "student_renewals", "student_fines", "student_notifications"],
                "teacher": ["teacher_dashboard", "teacher_book_catalog", "teacher_borrowing", "teacher_classrooms", "teacher_study_materials", "advance_booking"],
                "general": ["member_dashboard", "member_book_catalog", "member_borrowing_history", "member_book_requests", "member_prebooking", "member_renewals", "member_fines", "member_notifications", "member_payment_history"],
            }
            from subscriptions.features import library_has_feature
            portal_feature_access = {
                key: library_has_feature(library, key)
                for key in role_features.get(member.role, [])
            }
        except Exception:
            pass

        library = Library.objects.filter(user=user).first()
        if library is None:
            return {**empty_ctx, "portal_feature_access": portal_feature_access}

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

        from members.models import MemberApplication, MemberRegistrationRequest
        pending_app_count = MemberApplication.objects.filter(
            library=library,
            status__in=(
                MemberApplication.STATUS_SUBMITTED,
                MemberApplication.STATUS_UNDER_REVIEW,
                MemberApplication.STATUS_ID_VERIFICATION,
                MemberApplication.STATUS_DOCUMENT_VERIFICATION,
                MemberApplication.STATUS_INFORMATION_REQUIRED,
            ),
        ).count()
        pending_self_reg_count = (
            0
            if library.is_academic_institution
            else MemberRegistrationRequest.objects.filter(
                library=library,
                status=MemberRegistrationRequest.STATUS_PENDING_APPROVAL,
            ).count()
        )
        pending_regs_count = pending_app_count + pending_self_reg_count

        full_name = (user.get_full_name() or user.username or "AD").strip()
        initials = "".join(part[0].upper() for part in full_name.split()[:2] if part) or "AD"
        library_logo_b64 = ""
        if library.library_logo and library.library_logo_mime:
            raw_data = library.library_logo
            if isinstance(raw_data, memoryview):
                raw_data = raw_data.tobytes()
            elif not isinstance(raw_data, bytes):
                raw_data = bytes(raw_data)
            raw_b64 = base64.b64encode(raw_data).decode("ascii")
            library_logo_b64 = f"data:{library.library_logo_mime};base64,{raw_b64}"
        ctx = {
            "admin_unread_notifications_count": unread_count,
            "admin_recent_notifications": recent,
            "admin_active_prebookings_count": active_prebookings_count,
            "admin_pending_registrations_count": pending_regs_count,
            "admin_is_academic": library.is_academic_institution,
            "admin_library_name": library.library_name or "",
            "admin_user_initials": initials,
            "library_logo_b64": library_logo_b64,
            "portal_feature_access": portal_feature_access,
        }
        from subscriptions.features import library_has_active_subscription, library_has_feature
        ctx["admin_has_active_subscription"] = library_has_active_subscription(library)
        page_features = {
            "books": ["book_add", "book_edit", "book_delete", "book_import", "data_export", "barcode_generation", "stock_audit", "request_review"],
            "members": ["member_registration", "member_approval", "member_status", "member_delete", "member_edit", "clearance_certificates", "academic_records", "member_renewals", "overdue_reminders"],
            "transactions": ["book_issue", "book_return", "loan_renewal", "fine_management", "payment_management"],
            "finance": ["payment_management", "payment_receipts", "online_payments", "income_management", "expense_management", "procurement_management", "finance_reports", "finance_audit_log"],
            "reports": ["data_export"],
        }
        requested_features = {
            "library_dashboard", "book_list", "book_add", "book_categories", "stock_audit", "request_review",
            "member_profiles", "member_registration", "member_status", "clearance_certificates", "academic_records",
            "member_applications",
            "circulation_history", "book_issue", "overdue_management", "fine_management",
            "in_app_notifications",
            "reports", "data_export",
            "finance_operations", "payment_management", "income_management",
            "expense_management", "procurement_management", "finance_reports", "finance_audit_log",
        }
        requested_features.update(page_features.get(getattr(getattr(request, "resolver_match", None), "namespace", ""), []))
        if getattr(getattr(request, "resolver_match", None), "view_name", "") in (
            "accounts:admin_dashboard",
            "dashboard:admin_dashboard",
        ):
            requested_features.update((
                "book_add", "member_registration", "book_issue", "clearance_certificates",
                "booking_status", "library_statistics", "overdue_management",
            ))
        access = {key: library_has_feature(library, key) for key in requested_features}
        access["books_menu"] = any(
            access.get(key, False) for key in ("book_list", "book_add", "stock_audit", "request_review")
        )
        access["members_menu"] = any(
            access.get(key, False) for key in ("member_profiles", "member_registration", "member_status", "clearance_certificates")
        )
        access["transactions_menu"] = any(
            access.get(key, False) for key in ("circulation_history", "book_issue", "overdue_management", "fine_management")
        )
        access["finance_operations"] = any(
            access.get(key, False)
            for key in ("finance_operations", "payment_management", "income_management", "expense_management", "procurement_management", "finance_reports", "finance_audit_log")
        )
        ctx["admin_feature_access"] = access
        latest_unread = unread_qs.first()
        if latest_unread is not None:
            extra = f" (+{unread_count - 1} more)" if unread_count > 1 else ""
            action_link = (
                reverse("dashboard:notification_open", kwargs={"pk": latest_unread.pk})
                if latest_unread.has_direct_action
                else ""
            )
            ctx["site_notification"] = {
                "id": latest_unread.pk,
                "level": "info",
                "message": f"{latest_unread.title}{extra}",
                "action_link": action_link,
                "action_text": f"{latest_unread.action_label} →" if action_link else "",
                "link": reverse("dashboard:notifications"),
                "link_text": "View Notifications →",
            }
        return ctx
    except Exception:
        return empty_ctx
