"""
members/urls.py
"""

from django.urls import path
from . import views
from . import application_views

app_name = "members"

urlpatterns = [
    path("apply/", application_views.member_application_directory, name="application_directory"),
    path("apply/<str:library_code>/", application_views.member_application_register, name="application_register"),
    path("applications/track/", application_views.application_tracking, name="application_tracking"),
    path("applications/track/dashboard/", application_views.application_tracking_dashboard, name="application_tracking_dashboard"),
    path("applications/track/<int:pk>/respond/", application_views.application_submit_information, name="application_submit_information"),
    path("applications/track/<int:pk>/razorpay/order/", application_views.application_member_razorpay_order, name="application_member_razorpay_order"),
    path("applications/track/<int:pk>/razorpay/verify/", application_views.application_member_razorpay_verify, name="application_member_razorpay_verify"),
    path("applications/track/<int:pk>/razorpay/fail/", application_views.application_member_razorpay_fail, name="application_member_razorpay_fail"),
    path("applications/", application_views.member_applications_list, name="member_applications"),
    path("applications/<int:pk>/", application_views.member_application_detail, name="member_application_detail"),
    path("applications/<int:pk>/identity/", application_views.member_application_identity_document, name="member_application_identity"),
    path("applications/<int:pk>/photo/", application_views.member_application_photo, name="member_application_photo"),
    path("applications/<int:pk>/action/", application_views.member_application_action, name="member_application_action"),
    path("applications/<int:pk>/razorpay/order/", application_views.application_admin_razorpay_order, name="application_admin_razorpay_order"),
    path("applications/<int:pk>/razorpay/verify/", application_views.application_admin_razorpay_verify, name="application_admin_razorpay_verify"),
    path("applications/<int:pk>/razorpay/fail/", application_views.application_admin_razorpay_fail, name="application_admin_razorpay_fail"),
    path("applications/<int:pk>/responses/<int:response_id>/attachment/", application_views.member_application_response_attachment, name="member_application_response_attachment"),
    # ── Dashboard ──────────────────────────────────────────────────────────────
    # path("dashboard/", views.members_dashboard, name="members_dashboard"),

    # ── Member list views ──────────────────────────────────────────────────────
    path("", views.members_list, name="members_list"),
    path("active/", views.members_active, name="members_active"),
    path("inactive/", views.members_inactive, name="members_inactive"),
    path("passout/", views.members_passout, name="members_passout"),
    path("teachers/active/", views.teachers_active, name="teachers_active"),
    path("teachers/inactive-retired/", views.teachers_inactive_retired, name="teachers_inactive_retired"),

    # ── Member CRUD & Bulk ─────────────────────────────────────────────────────
    path("add/", views.member_add, name="member_add"),
    path("import/", views.member_import_bulk, name="member_import_bulk"),
    path("import/template/", views.download_member_import_template, name="download_member_import_template"),
    path("batch-promote/", views.member_batch_promote, name="member_batch_promote"),
    path("<int:pk>/", views.member_detail, name="member_detail"),
    path("<int:pk>/edit/", views.member_edit, name="member_edit"),
    path("<int:pk>/delete/", views.member_delete, name="member_delete"),
    path("<int:pk>/photo/", views.member_photo, name="member_photo"),
    path("<int:pk>/govt-id/", views.member_govt_id_document, name="member_govt_id_document"),
    path("<int:pk>/id-card/", views.member_id_card, name="member_id_card"),
    path("<int:pk>/id-card/preview/", views.member_id_card_preview, name="member_id_card_preview"),
    path("<int:pk>/email-id-card/", views.member_email_id_card, name="member_email_id_card"),
    path("<int:pk>/renew-validity/", views.member_renew_validity, name="member_renew_validity"),
    path("verify-card/<int:pk>/<str:sig>/", views.verify_member_card, name="verify_card"),

    # ── Self-registration approvals (non-academic libraries) ───────────────────
    path("registrations/", views.member_registrations_list, name="member_registrations"),
    path("registrations/<int:pk>/approve/", views.member_registration_approve, name="member_registration_approve"),
    path("registrations/<int:pk>/reject/", views.member_registration_reject, name="member_registration_reject"),
    path("registrations/renewals/<int:pk>/verify-payment/", views.member_renewal_verify_payment, name="member_renewal_verify_payment"),
    path("registrations/renewals/<int:pk>/approve/", views.member_renewal_approve, name="member_renewal_approve"),
    path("registrations/renewals/<int:pk>/reject/", views.member_renewal_reject, name="member_renewal_reject"),
    path("registrations/renewals/<int:pk>/retry-card/", views.member_renewal_card_retry, name="member_renewal_card_retry"),

    # ── Member actions ─────────────────────────────────────────────────────────
    path("<int:pk>/reactivate/", views.member_reactivate, name="member_reactivate"),
    path("<int:pk>/add-leave/", views.teacher_add_leave, name="teacher_add_leave"),
    path("<int:pk>/mark-cleared/", views.member_mark_cleared, name="member_mark_cleared"),
    path("<int:pk>/send-reminder/", views.send_reminder, name="send_reminder"),
    path("<int:pk>/send-portal-login/", views.member_send_portal_credentials, name="member_send_portal_credentials"),

    # ── Clearance ──────────────────────────────────────────────────────────────
    path("clearance/check/", views.clearance_check, name="clearance_check"),
    path("clearance/cleared/", views.cleared_members, name="cleared_members"),
    path("clearance/pending/", views.pending_clearance, name="pending_clearance"),
    path("clearance/requests/<int:pk>/action/", views.clearance_request_action, name="clearance_request_action"),
    path("<int:pk>/clearance-certificate/", views.clearance_certificate, name="clearance_certificate"),
    path("verify-clearance/<int:pk>/<str:sig>/", views.verify_clearance, name="verify_clearance"),
    path("<int:pk>/issue-clearance/", views.issue_clearance, name="issue_clearance"),

    # ── Lookup management (settings / admin-like pages) ────────────────────────
    path("settings/departments/", views.department_list, name="department_list"),
    path("settings/departments/<int:pk>/delete/", views.department_delete, name="department_delete"),

    path("settings/courses/", views.course_list, name="course_list"),
    path("settings/courses/<int:pk>/delete/", views.course_delete, name="course_delete"),

    path("settings/academic-years/", views.academic_year_list, name="academic_year_list"),
    path("settings/academic-years/<int:pk>/delete/", views.academic_year_delete, name="academic_year_delete"),

    path("settings/semesters/", views.semester_list, name="semester_list"),
    path("settings/semesters/<int:pk>/delete/", views.semester_delete, name="semester_delete"),
]
