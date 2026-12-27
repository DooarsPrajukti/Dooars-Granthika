"""
portal/urls.py
==============
URL routing for dedicated Student, Teacher, and Rural/Urban Library Member portals.
Mount at: path("portal/", include("portal.urls"))
"""

from django.urls import path
from . import views

app_name = "portal"

urlpatterns = [
    # Entry selector + Logout + Notifications
    path("", views.portal_home, name="portal_home"),
    path("library-logo/", views.portal_library_logo, name="library_logo"),
    path("member-photo/", views.portal_member_photo, name="member_photo"),
    path("logout/", views.portal_logout, name="portal_logout"),
    path("change-password/", views.portal_change_password, name="change_password"),
    path("notifications/read-all/", views.mark_all_notifications_read, name="notifications_read_all"),
    path("notifications/mark-seen/", views.mark_portal_notifications_seen, name="notifications_mark_seen"),
    path("notifications/live/", views.portal_notifications_live_fragment, name="notifications_live_fragment"),
    path("notifications/<int:pk>/read/", views.mark_notification_read, name="notification_read"),
    path("id-card/", views.portal_id_card, name="id_card"),
    path("id-card/download/", views.portal_id_card_download, name="id_card_download"),
    path("pickup/pending-approval/", views.pickup_approval_pending, name="pickup_approval_pending"),
    path("pickup/dismiss/", views.dismiss_pickup_popup, name="pickup_dismiss"),
    path("pickup/decision/", views.decide_pickup_request, name="pickup_decide"),
    path("pickup/confirm-copy/", views.student_scan_issue_qr, name="student_scan_issue_qr"),
    path("clearance/", views.portal_clearance, name="clearance_request"),
    path("clearance/requests/<int:pk>/cancel/", views.portal_cancel_clearance_request, name="clearance_request_cancel"),
    path("clearance/certificate/", views.portal_clearance_certificate, name="clearance_certificate"),
    path("books/<int:book_id>/reviews/", views.portal_book_reviews, name="book_reviews"),
    path("book-requests/", views.portal_book_requests, name="book_requests"),
    path("book-requests/<int:pk>/cancel/", views.portal_cancel_book_request, name="book_request_cancel"),
    path("fines/", views.portal_my_fines, name="my_fines"),
    path("fines/order/", views.portal_create_fine_order, name="create_fine_order"),
    path("fines/success/", views.portal_fine_payment_success, name="fine_payment_success"),
    path("fines/receipt/<int:payment_id>/", views.portal_fine_receipt, name="fine_receipt"),
    path("google-drive/", views.portal_drive_backup, name="drive_backup"),

    # Role-specific Login URLs
    path("student/login/", views.student_login, name="student_login"),
    path("teacher/login/", views.teacher_login, name="teacher_login"),
    path("member/login/",  views.member_login,  name="member_login"),

    # Public Member Self-Registration + Payment (Non-Academic Libraries Only)
    path("self-register/", views.member_self_register_directory, name="member_self_register"),
    path("self-register/pay/<str:request_code>/", views.member_self_register_payment, name="member_self_register_payment"),
    path("self-register/pay/<str:request_code>/verify/", views.member_self_register_razorpay_verify, name="member_self_register_razorpay_verify"),
    path("self-register/status/<str:request_code>/", views.member_self_register_status, name="member_self_register_status"),
    path("self-register/<str:library_code>/", views.member_self_register_form, name="member_self_register_library"),

    # ── Institution Student Portal ───────────────────────────────────────────
    path("student/",                       views.student_dashboard,       name="student_dashboard"),
    path("student/books/",                 views.student_books,           name="student_books"),
    path("student/loans/",                 views.student_loans,           name="student_loans"),
    path("student/loans/live/", views.student_loans, name="student_loans_fragment"),
    path("student/prebookings/",           views.student_prebookings,     name="student_prebookings"),
    path("student/prebookings/live/", views.student_prebookings_fragment, name="student_prebookings_fragment"),
    path("student/prebook/<int:book_id>/", views.student_prebook_book,    name="student_prebook_book"),
    path("student/prebooking/<int:pk>/cancel/", views.student_cancel_prebooking, name="student_cancel_prebooking"),
    path("student/classrooms/",            views.student_classrooms,      name="student_classrooms"),
    path("student/classrooms/<int:pk>/",   views.student_classroom_detail, name="student_classroom_detail"),
    path("student/materials/<int:pk>/download/", views.download_study_material, name="student_download_material"),

    # ── Institution Teacher Portal ───────────────────────────────────────────
    path("teacher/",                              views.teacher_dashboard,        name="teacher_dashboard"),
    path("teacher/classrooms/",                   views.teacher_classrooms,       name="teacher_classrooms"),
    path("teacher/classrooms/create/",            views.teacher_classroom_create, name="teacher_classroom_create"),
    path("teacher/classrooms/<int:pk>/",          views.teacher_classroom_detail, name="teacher_classroom_detail"),
    path("teacher/classrooms/<int:pk>/enroll/",   views.teacher_enroll_students,  name="teacher_enroll_students"),
    path("teacher/classrooms/<int:pk>/remove/<int:student_id>/", views.teacher_remove_student, name="teacher_remove_student"),
    path("teacher/classrooms/<int:pk>/upload/",   views.teacher_upload_material,  name="teacher_upload_material"),
    path("teacher/materials/<int:pk>/delete/",    views.teacher_delete_material,  name="teacher_delete_material"),
    path("teacher/materials/<int:pk>/download/",  views.download_study_material,  name="teacher_download_material"),
    path("teacher/books/",                        views.teacher_books,            name="teacher_books"),
    path("teacher/loans/",                        views.teacher_loans,            name="teacher_loans"),
    path("teacher/loans/live/", views.teacher_loans, name="teacher_loans_fragment"),
    path("teacher/prebookings/",                  views.teacher_prebookings,      name="teacher_prebookings"),
    path("teacher/prebookings/live/", views.teacher_prebookings_fragment, name="teacher_prebookings_fragment"),
    path("teacher/prebook/<int:book_id>/",        views.teacher_prebook_book,     name="teacher_prebook_book"),
    path("teacher/prebooking/<int:pk>/cancel/",   views.teacher_cancel_prebooking, name="teacher_cancel_prebooking"),

    # ── Rural & Urban Library Member Portal ──────────────────────────────────
    path("member/",                       views.member_dashboard,         name="member_dashboard"),
    path("member/renew/",                  views.member_renewal_request,    name="member_renewal_request"),
    path("member/renew/<str:request_code>/pay/", views.member_renewal_payment, name="member_renewal_payment"),
    path("member/renew/<str:request_code>/verify/", views.member_renewal_razorpay_verify, name="member_renewal_razorpay_verify"),
    path("member/renew/<str:request_code>/status/", views.member_renewal_status, name="member_renewal_status"),
    path("member/books/",                 views.member_books,             name="member_books"),
    path("member/libraries/",             views.member_library_catalog,   name="member_library_catalog"),
    path("member/loans/",                 views.member_loans,             name="member_loans"),
    path("member/loans/live/", views.member_loans, name="member_loans_fragment"),
    path("member/prebookings/",           views.member_prebookings,       name="member_prebookings"),
    path("member/prebookings/live/", views.member_prebookings_fragment, name="member_prebookings_fragment"),
    path("member/prebook/<int:book_id>/", views.member_prebook_book,      name="member_prebook_book"),
    path("member/prebooking/<int:pk>/cancel/", views.member_cancel_prebooking, name="member_cancel_prebooking"),
]
