from django.http import JsonResponse
from django.shortcuts import render
from django.utils.deprecation import MiddlewareMixin


ROUTE_ENTITLEMENTS = {
    "books:book_list": "book_list", "books:book_detail": "book_list",
    "books:book_create": "book_add", "books:book_update": "book_edit",
    "books:book_delete": "book_delete", "books:stock_dashboard": "book_list",
    "books:update_stock": "book_edit", "books:import_books_excel": "book_import",
    "books:download_import_template": "book_import", "books:export_books": "data_export",
    "books:export_books_excel": "data_export", "books:book_labels_preview": "barcode_generation",
    "books:book_labels_pdf": "barcode_pdf_export", "books:catalogue_labels_preview": "barcode_generation",
    "books:catalogue_labels_pdf": "barcode_pdf_export", "books:borrow_copy": "book_issue",
    "books:return_copy": "book_return", "books:acquisition_requests": "request_review",
    "transactions:transaction_list": "circulation_history", "transactions:issue_book": "book_issue",
    "transactions:scan_to_issue": "book_issue",
    "transactions:scan_issue_member_api": "book_issue", "transactions:scan_issue_execute_api": "book_issue",
    "transactions:transaction_detail": "circulation_history", "transactions:return_book": "book_return",
    "transactions:scan_to_return": "book_return", "transactions:scan_lookup_api": "book_return",
    "transactions:scan_return_member_api": "book_return",
    "transactions:scan_return_book_api": "book_return", "transactions:scan_return_execute_api": "book_return",
    "transactions:renew_book": "loan_renewal", "transactions:overdue_list": "overdue_management",
    "transactions:fine_list": "fine_management", "transactions:mark_fine_paid": "payment_management",
    "transactions:waive_fine": "fine_management", "transactions:missing_books": "book_list",
    "transactions:mark_lost": "book_edit", "transactions:mark_recovered": "book_edit",
    "transactions:add_penalty": "fine_management", "transactions:export_transactions": "data_export",
    "reports:overview": "reports", "reports:transactions": "reports", "reports:books": "reports",
    "reports:members": "reports", "reports:fines": "reports", "reports:overdue": "reports",
    "reports:inventory": "reports", "reports:export_transactions": "data_export",
    "reports:export_books": "data_export", "reports:export_members": "data_export",
    "reports:export_fines": "data_export", "reports:export_overdue": "data_export",
    "reports:export_inventory": "data_export",
    "members:members_list": "member_profiles", "members:members_active": "member_status",
    "members:members_inactive": "member_status", "members:members_passout": "member_status",
    "members:teachers_active": "member_status", "members:teachers_inactive_retired": "member_status",
    "members:member_add": "member_registration", "members:member_import_bulk": "member_registration",
    "members:member_batch_promote": "member_edit", "members:member_detail": "member_profiles",
    "members:member_edit": "member_edit", "members:member_delete": "member_delete",
    "members:member_photo": "member_profiles", "members:member_id_card": "barcode_generation",
    "members:member_id_card_preview": "barcode_generation",
    "members:member_email_id_card": "barcode_generation", "members:member_renew_validity": "member_status",
    "members:member_registrations": "member_applications", "members:member_registration_approve": "member_approval",
    "members:member_registration_reject": "member_approval", "members:member_reactivate": "member_status",
    "members:member_application_detail": "member_applications", "members:member_application_identity": "member_applications",
    "members:member_application_photo": "member_applications", "members:member_application_action": "member_approval",
    "members:member_application_response_attachment": "member_applications",
    "members:member_mark_cleared": "clearance_certificates", "members:member_send_portal_credentials": "member_profiles",
    "members:clearance_check": "clearance_certificates", "members:cleared_members": "clearance_certificates",
    "members:pending_clearance": "clearance_certificates", "members:clearance_request_action": "clearance_certificates",
    "members:clearance_certificate": "clearance_certificates", "members:issue_clearance": "clearance_certificates",
    "portal:student_dashboard": "student_dashboard", "portal:student_books": "student_book_catalog",
    "portal:student_loans": "student_borrowed_books", "portal:student_loans_fragment": "student_borrowed_books",
    "portal:student_prebookings": "student_prebooking", "portal:student_prebookings_fragment": "student_prebooking",
    "portal:student_prebook_book": "student_prebooking", "portal:student_cancel_prebooking": "student_prebooking",
    "portal:student_classrooms": "student_dashboard", "portal:student_classroom_detail": "student_dashboard",
    "portal:student_submit_assignment": "student_dashboard", "portal:student_ask_question": "student_dashboard",
    "portal:student_post_discussion_comment": "student_dashboard",
    "portal:student_download_submission": "student_dashboard",
    "portal:student_download_material": "student_dashboard",
    "portal:student_download_announcement_attachment": "student_dashboard",
    "portal:student_download_discussion_attachment": "student_dashboard",
    "portal:teacher_dashboard": "teacher_dashboard",
    "portal:teacher_classrooms": "teacher_classrooms", "portal:teacher_classroom_create": "teacher_classrooms",
    "portal:teacher_classroom_detail": "teacher_classrooms", "portal:teacher_add_subject": "teacher_classrooms",
    "portal:teacher_assign_teacher": "teacher_classrooms", "portal:teacher_remove_teacher_assignment": "teacher_classrooms",
    "portal:teacher_update_student_access": "teacher_classrooms",
    "portal:teacher_post_announcement": "teacher_classrooms", "portal:teacher_announcement_action": "teacher_classrooms",
    "portal:teacher_delete_announcement": "teacher_classrooms", "portal:teacher_download_announcement_attachment": "teacher_classrooms",
    "portal:teacher_reply_question": "teacher_classrooms", "portal:teacher_discussion_action": "teacher_classrooms",
    "portal:teacher_download_discussion_attachment": "teacher_classrooms",
    "portal:teacher_evaluate_submission": "teacher_classrooms",
    "portal:teacher_download_submission": "teacher_classrooms",
    "portal:teacher_enroll_students": "teacher_classrooms",
    "portal:teacher_remove_student": "teacher_classrooms", "portal:teacher_upload_material": "teacher_study_materials",
    "portal:teacher_delete_material": "teacher_study_materials", "portal:teacher_download_material": "teacher_study_materials",
    "portal:teacher_save_schedule": "teacher_classrooms", "portal:teacher_schedule_action": "teacher_classrooms",
    "portal:teacher_result_create": "teacher_classrooms", "portal:teacher_result_detail": "teacher_classrooms",
    "portal:teacher_result_excel_template": "teacher_classrooms", "portal:teacher_result_excel_upload": "teacher_classrooms",
    "portal:teacher_result_excel_confirm": "teacher_classrooms", "portal:teacher_result_manual_save": "teacher_classrooms",
    "portal:teacher_result_publish": "teacher_classrooms",
    "portal:teacher_books": "teacher_book_catalog", "portal:teacher_loans": "teacher_borrowing",
    "portal:teacher_loans_fragment": "teacher_borrowing", "portal:teacher_prebookings": "advance_booking",
    "portal:teacher_prebookings_fragment": "advance_booking", "portal:teacher_prebook_book": "advance_booking",
    "portal:teacher_cancel_prebooking": "advance_booking", "portal:member_dashboard": "member_dashboard",
    "portal:member_renewal_request": "member_renewals", "portal:member_renewal_payment": ("member_renewals", "online_payments"),
    "portal:member_renewal_razorpay_verify": ("member_renewals", "online_payments"), "portal:member_renewal_status": "member_renewals",
    "portal:member_books": "member_book_catalog", "portal:member_library_catalog": "member_book_catalog",
    "portal:member_loans": "member_borrowing_history", "portal:member_loans_fragment": "member_borrowing_history",
    "portal:member_prebookings": "member_prebooking", "portal:member_prebookings_fragment": "member_prebooking",
    "portal:member_prebook_book": "member_prebooking", "portal:member_cancel_prebooking": "member_prebooking",
    "portal:book_requests": "member_book_requests", "portal:book_request_cancel": "member_book_requests",
    "portal:member_self_register_library": "member_applications",
    "portal:member_self_register_payment": ("member_applications", "online_payments"),
    "portal:member_self_register_razorpay_verify": ("member_applications", "online_payments"),
    "portal:member_self_register_status": "member_applications",
    "portal:my_fines": "member_fines", "portal:create_fine_order": ("member_fines", "online_payments"),
    "portal:fine_payment_success": ("member_fines", "online_payments"), "portal:fine_receipt": "member_payment_history",
    "portal:clearance_request": "clearance_certificates", "portal:clearance_request_cancel": "clearance_certificates",
    "portal:clearance_certificate": "clearance_certificates", "portal:notification_read": "in_app_notifications",
    "portal:notifications_read_all": "in_app_notifications", "portal:notifications_mark_seen": "in_app_notifications",
    "portal:notifications_live_fragment": "in_app_notifications",
    "portal:pickup_approval_pending": "book_issue",
    "portal:pickup_dismiss": "book_issue",
    "portal:pickup_decide": "book_issue",
    "portal:student_scan_issue_qr": "advance_booking",
    "portal:drive_backup": "backup_download",
    "portal:student_login": "student_portal", "portal:teacher_login": "teacher_portal",
    "portal:member_login": "member_portal",
    "books:stock_audit_list": "stock_audit", "books:stock_audit_detail": "stock_audit",
    "books:stock_audit_scan": "stock_audit", "books:stock_audit_complete": "stock_audit",
    "books:stock_audit_export": "stock_audit", "books:book_cover": "book_cover_management",
    "dashboard:notifications": "in_app_notifications", "dashboard:notifications_read_all": "in_app_notifications",
    "dashboard:notifications_mark_seen": "in_app_notifications", "dashboard:notification_read": "in_app_notifications",
    "dashboard:notification_open": "in_app_notifications", "dashboard:site_notification_fragment": "in_app_notifications",
    "dashboard:update_prebooking_status": "booking_status", "dashboard:prebookings_live_fragment": "booking_status",
    "dashboard:notification_badge_fragment": "in_app_notifications", "dashboard:topbar_notifications_fragment": "in_app_notifications",
    "dashboard:registrations_badge_fragment": "member_applications",
    "finance:process_payment": "payment_management", "finance:cash_payment": "payment_management",
    "finance:waive_fine": "fine_management", "finance:payment_receipt": "payment_receipts",
    "finance:confirm_recovery": "payment_management", "finance:process_payment_legacy": "payment_management",
    "finance:cash_payment_legacy": "payment_management", "finance:confirm_recovery_legacy": "payment_management",
    "finance:payment_receipt_legacy": "payment_receipts", "finance:create_online_order": ("payment_management", "online_payments"),
    "finance:payment_success": "online_payments", "finance:member_fine_summary": "fine_management",
    "finance:income_list": "income_management", "finance:expense_list": "expense_management",
    "finance:add_expense": "expense_management", "finance:edit_expense": "expense_management",
    "finance:delete_expense": "expense_management", "finance:overview": "finance_operations",
    "finance:daily_collection": "finance_reports", "finance:cash_book": "finance_reports",
    "finance:profit_loss": "finance_reports", "finance:vendor_list": "procurement_management",
    "finance:vendor_delete": "procurement_management", "finance:purchase_list": "procurement_management",
    "finance:mark_purchase_paid": "procurement_management", "finance:audit_log": "finance_audit_log",
    "members:member_renewal_verify_payment": "member_renewals", "members:member_renewal_approve": "member_renewals",
    "members:member_renewal_reject": "member_renewals", "members:member_renewal_card_retry": "member_renewals",
    "members:teacher_add_leave": "member_status", "members:send_reminder": "overdue_reminders",
    "members:department_list": "academic_records", "members:department_delete": "academic_records",
    "members:course_list": "academic_records", "members:course_delete": "academic_records",
    "members:academic_year_list": "academic_records", "members:academic_year_delete": "academic_records",
    "members:semester_list": "academic_records", "members:semester_delete": "academic_records",
    "members:verify_card": "member_profiles", "members:download_member_import_template": "member_registration",
    "accounts:regen_code": "account_profile",
    "gdrive_connect": "backup_download", "gdrive_callback": "backup_download",
    "gdrive_sync_now": "backup_download", "gdrive_toggle_auto": "backup_download",
    "gdrive_disconnect": "backup_download", "gdrive_download_zip": "backup_download",
    "core:gdrive_connect": "backup_download", "core:gdrive_callback": "backup_download",
    "core:gdrive_sync_now": "backup_download", "core:gdrive_toggle_auto": "backup_download",
    "core:gdrive_disconnect": "backup_download", "core:gdrive_download_zip": "backup_download",
}


def route_entitlement(route_name, request=None):
    """Resolve every tenant route to a registered feature, including new routes."""
    member = getattr(getattr(request, "user", None), "member_profile", None) if request is not None else None
    if member is not None and route_name in {
        "portal:my_fines", "portal:create_fine_order", "portal:fine_payment_success",
        "portal:fine_receipt", "api:portal_fines",
    }:
        role_prefix = "member" if member.role == "general" else "student"
        if route_name == "portal:fine_receipt":
            return f"{role_prefix}_payment_history"
        fine_feature = f"{role_prefix}_fines"
        if route_name in {"portal:create_fine_order", "portal:fine_payment_success"}:
            return (fine_feature, "online_payments")
        return fine_feature

    feature = ROUTE_ENTITLEMENTS.get(route_name)
    if feature:
        return feature
    namespace, _, name = (route_name or "").partition(":")
    if namespace == "books":
        return "book_list"
    if namespace == "transactions":
        if "fine" in name or "penalty" in name or "lost" in name or "recovered" in name:
            return "fine_management"
        if "renew" in name:
            return "loan_renewal"
        if "overdue" in name:
            return "overdue_management"
        if "lookup" in name or "search" in name or "suggestion" in name or "cover" in name or "photo" in name:
            return "circulation_history"
        return "circulation_history"
    if namespace == "reports":
        return "data_export" if name.startswith("export_") else "reports"
    if namespace == "finance":
        return "finance_operations"
    if namespace == "members":
        if "clearance" in name or "cleared" in name:
            return "clearance_certificates"
        if "application" in name or "registration" in name:
            return "member_applications"
        if "renew" in name:
            return "member_renewals"
        return "member_profiles"
    if namespace == "dashboard":
        return "in_app_notifications"
    if namespace == "portal" and request is not None:
        member = getattr(getattr(request, "user", None), "member_profile", None)
        if member is not None:
            role_features = {
                "student": "student_portal",
                "teacher": "teacher_portal",
                "general": "member_portal",
            }
            return role_features.get(member.role, "member_portal")
    return None


_API_FEATURE_EXEMPT_ROUTES = {
    "api:token_obtain_pair", "api:token_refresh", "api:otp_request", "api:otp_verify",
    "api:me", "api:subscriptions", "api:schema", "api:swagger_ui", "api:redoc",
}

_API_PREFIX_FEATURES = {
    "category": "book_categories", "book": "book_list", "book-copy": "book_list",
    "stock-audit": "stock_audit", "acquisition-request": "request_review",
    "department": "academic_records", "course": "academic_records",
    "academic-year": "academic_records", "semester": "academic_records",
    "member": "member_profiles", "clearance-request": "clearance_certificates",
    "transaction": "circulation_history", "missing-book": "book_list",
    "fine": "fine_management", "payment": "payment_management", "expense": "expense_management",
    "vendor": "procurement_management", "book-purchase": "procurement_management",
    "library-notification": "in_app_notifications",
    "portal-book": "student_book_catalog", "portal-loan": "student_borrowed_books",
    "portal-prebooking": "advance_booking", "portal-clearance": "clearance_certificates",
    "portal-book-request": "student_book_requests", "portal-classroom": "student_dashboard",
    "portal-notification": "in_app_notifications", "dashboard_summary": "library_dashboard",
    "google_drive": "backup_download", "portal_fines": "student_fines",
}


_ADMIN_CLASSROOM_ACTION_ROUTES = {
    "portal:teacher_add_subject", "portal:teacher_assign_teacher",
    "portal:teacher_remove_teacher_assignment", "portal:teacher_update_student_access",
    "portal:teacher_post_announcement", "portal:teacher_announcement_action",
    "portal:teacher_delete_announcement", "portal:teacher_download_announcement_attachment",
    "portal:teacher_reply_question", "portal:teacher_discussion_action",
    "portal:teacher_download_discussion_attachment", "portal:teacher_evaluate_submission",
    "portal:teacher_download_submission", "portal:teacher_enroll_students",
    "portal:teacher_remove_student", "portal:teacher_upload_material",
    "portal:teacher_delete_material", "portal:teacher_download_material",
    "portal:teacher_save_schedule", "portal:teacher_schedule_action",
    "portal:teacher_result_create", "portal:teacher_result_detail",
    "portal:teacher_result_excel_template", "portal:teacher_result_excel_upload",
    "portal:teacher_result_excel_confirm", "portal:teacher_result_manual_save",
    "portal:teacher_result_publish",
}


def get_required_features_for_route(route_name: str, request=None) -> list[str]:
    """Resolve all required catalog features for any tenant web or API route."""
    if not route_name:
        return []
    if route_name == "portal:student_scan_issue_qr" and request is not None:
        member = getattr(getattr(request, "user", None), "member_profile", None)
        if member and member.role == "student":
            return ["student_prebooking"]
        if member and member.role == "general":
            return ["member_prebooking"]
        return ["advance_booking"]
    if route_name in ("portal:book_requests", "portal:book_request_cancel") and request is not None:
        member = getattr(getattr(request, "user", None), "member_profile", None)
        if member and member.role == "student":
            return ["student_book_requests"]
        if member and member.role == "teacher":
            return ["teacher_portal"]
        return ["member_book_requests"]

    feature = route_entitlement(route_name, request)
    required_features = list(feature) if isinstance(feature, (tuple, list)) else ([feature] if feature else [])

    if route_name.startswith("api:") and route_name not in _API_FEATURE_EXEMPT_ROUTES:
        required_features.append("api_access")
        api_name = route_name.partition(":")[2]
        api_prefix = api_name.rsplit("-", 1)[0] if "-" in api_name else api_name
        endpoint_feature = _API_PREFIX_FEATURES.get(api_prefix)
        member = (
            getattr(request.user, "member_profile", None)
            if request is not None and getattr(request, "user", None) and request.user.is_authenticated
            else None
        )
        if member and api_prefix == "portal_fines":
            endpoint_feature = "member_fines" if member.role == "general" else "student_fines"
        if member and api_prefix.startswith("portal-"):
            role_features = {
                "student": {
                    "portal-book": "student_book_catalog", "portal-loan": "student_borrowed_books",
                    "portal-prebooking": "student_prebooking", "portal-book-request": "student_book_requests",
                    "portal-classroom": "student_dashboard",
                },
                "teacher": {
                    "portal-book": "teacher_book_catalog", "portal-loan": "teacher_borrowing",
                    "portal-prebooking": "advance_booking", "portal-book-request": "teacher_portal",
                    "portal-classroom": "teacher_classrooms",
                },
                "general": {
                    "portal-book": "member_book_catalog", "portal-loan": "member_borrowing_history",
                    "portal-prebooking": "member_prebooking", "portal-book-request": "member_book_requests",
                    "portal-classroom": "member_portal",
                },
            }
            endpoint_feature = role_features.get(member.role, {}).get(api_prefix, endpoint_feature)
        if endpoint_feature and endpoint_feature not in required_features:
            required_features.append(endpoint_feature)

    if not required_features and route_name.startswith("books:"):
        required_features = ["book_list"]
    elif not required_features and route_name.startswith("transactions:"):
        required_features = ["circulation_history"]
    elif not required_features and route_name.startswith("reports:"):
        required_features = ["reports"]
    elif not required_features and route_name.startswith("members:"):
        required_features = ["member_applications" if "application" in route_name else "member_profiles"]
    elif not required_features and route_name.startswith("portal:") and request is not None:
        member = (
            getattr(request.user, "member_profile", None)
            if getattr(request, "user", None) and request.user.is_authenticated
            else None
        )
        if member is not None:
            required_features = [{"student": "student_portal", "teacher": "teacher_portal"}.get(member.role, "member_portal")]
    return required_features


class SubscriptionEntitlementMiddleware(MiddlewareMixin):
    """Backend enforcement for catalog-controlled tenant routes."""

    def _library_for_request(self, request, view_kwargs):
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            library = getattr(user, "library", None)
            if library is not None:
                return library
            member = getattr(user, "member_profile", None)
            if member is not None:
                try:
                    return member.owner.library
                except Exception:
                    return None
        library_code = (view_kwargs or {}).get("library_code")
        if library_code:
            from accounts.models import Library
            return Library.objects.filter(library_code=library_code).first()
        request_code = (view_kwargs or {}).get("request_code")
        if request_code:
            from members.models import MemberRegistrationRequest
            registration = MemberRegistrationRequest.objects.select_related("library").filter(request_code=request_code).first()
            if registration:
                return registration.library
        return None

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        route_name = getattr(match, "view_name", "") if match else ""
        required_features = get_required_features_for_route(route_name, request)
        if not required_features:
            return None
        library = self._library_for_request(request, view_kwargs)
        if library is None:
            return None
        from subscriptions.views import _resolve_subscription
        _resolve_subscription(library)
        from subscriptions.features import evaluate_library_feature, library_has_feature
        if all(library_has_feature(library, required) for required in required_features):
            return None
        denied_feature = next(
            (required for required in required_features if not library_has_feature(library, required)),
            required_features[0],
        )
        denied_eval = evaluate_library_feature(library, denied_feature)
        if denied_eval["status_code"] == "disabled_by_company":
            detail = "This capability has been disabled by the company platform administrator."
        elif denied_eval["locked_by_company"]:
            detail = "This capability is locked for this library by the company platform administrator."
        else:
            detail = "This capability is not included in the library's active subscription plan."
        if request.path.startswith("/api/") or "application/json" in request.headers.get("Accept", ""):
            return JsonResponse(
                {
                    "detail": detail,
                    "feature": denied_feature,
                    "status_code": denied_eval["status_code"],
                    "status_label": denied_eval["status_label"],
                },
                status=403,
            )
        is_library_admin = bool(
            getattr(getattr(request, "user", None), "is_authenticated", False)
            and getattr(request.user, "library", None) is not None
        )
        return render(
            request,
            "subscriptions/feature_locked.html",
            {
                "detail": detail,
                "feature": denied_feature,
                "status_code": denied_eval["status_code"],
                "status_label": denied_eval["status_label"],
                "locked_by_company": denied_eval["locked_by_company"],
                "is_library_admin": is_library_admin,
            },
            status=403,
        )

