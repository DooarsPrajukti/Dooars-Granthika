"""
members/urls.py
"""

from django.urls import path
from . import views

app_name = "members"

urlpatterns = [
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
    path("<int:pk>/id-card/", views.member_id_card, name="member_id_card"),
    path("<int:pk>/email-id-card/", views.member_email_id_card, name="member_email_id_card"),
    path("<int:pk>/renew-validity/", views.member_renew_validity, name="member_renew_validity"),
    path("verify-card/<int:pk>/<str:sig>/", views.verify_member_card, name="verify_card"),

    # ── Self-registration approvals (non-academic libraries) ───────────────────
    path("registrations/", views.member_registrations_list, name="member_registrations"),
    path("registrations/<int:pk>/approve/", views.member_registration_approve, name="member_registration_approve"),
    path("registrations/<int:pk>/reject/", views.member_registration_reject, name="member_registration_reject"),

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