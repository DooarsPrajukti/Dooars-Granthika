from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone
from subscriptions.features import member_capacity_lock

from .models import Member, MemberApplication, MemberApplicationStatusHistory


@transaction.atomic
def change_application_status(application, new_status, *, actor=None, applicant_remarks="", internal_remarks=""):
    application = MemberApplication.objects.select_for_update().get(pk=application.pk)
    old_status = application.status
    if old_status == new_status:
        return application
    if new_status not in dict(MemberApplication.STATUS_CHOICES):
        raise ValueError("Unknown application status.")
    if old_status in (MemberApplication.STATUS_REJECTED, MemberApplication.STATUS_ACCOUNT_ACTIVATED):
        raise ValueError("This application is already in a final status.")
    application.status = new_status
    application.applicant_remarks = applicant_remarks.strip()
    application.internal_remarks = internal_remarks.strip()
    if actor:
        application.reviewed_by = actor
    fields = ["status", "applicant_remarks", "internal_remarks", "reviewed_by", "updated_at"]
    application.save(update_fields=fields)
    MemberApplicationStatusHistory.objects.create(
        application=application,
        previous_status=old_status,
        new_status=new_status,
        changed_by=actor,
        applicant_remarks=applicant_remarks.strip(),
        internal_remarks=internal_remarks.strip(),
    )
    return application


@transaction.atomic
def approve_member_application(application, *, actor):
    application = MemberApplication.objects.select_for_update().select_related("library", "department", "class_course").get(pk=application.pk)
    if application.status in (MemberApplication.STATUS_APPROVED, MemberApplication.STATUS_ACCOUNT_ACTIVATED) and application.member_id:
        return application.member, False
    if application.status == MemberApplication.STATUS_REJECTED:
        raise ValueError("A rejected application cannot be approved.")

    owner = application.library.user
    if Member.objects.filter(owner=owner, email__iexact=application.email).exists():
        raise ValueError("A member with this email already exists in this institution.")
    if application.category in ("student", "teacher"):
        if not application.department_id or not application.class_course_id:
            raise ValueError("Student and teacher applications require a department and class/course.")
        if application.department.owner_id != owner.pk or application.class_course.owner_id != owner.pk:
            raise ValueError("The department and class/course must belong to this institution.")

    with member_capacity_lock(application.library, 1):
        member = Member.objects.create(
            owner=owner,
            role=application.category,
            first_name=application.first_name,
            last_name=application.last_name,
            email=application.email,
            phone=application.phone,
            date_of_birth=application.date_of_birth,
            gender="O",
            photo=bytes(application.photo),
            photo_mime_type=application.photo_mime_type,
            govt_id_type=application.id_type if application.category == "general" else "",
            govt_id_document=bytes(application.identity_document) if application.identity_document else None,
            govt_id_document_mime=application.identity_document_mime_type if application.identity_document else "",
            govt_id_document_name=application.identity_document_name if application.identity_document else "",
            department=application.department if application.category in ("student", "teacher") else None,
            course=application.class_course if application.category in ("student", "teacher") else None,
            status="active",
        )
    username = member.member_id
    if User.objects.filter(username__iexact=username).exists():
        member.delete()
        raise ValueError("The generated member login ID conflicts with an existing account. Please retry approval.")
    user = User(username=username, email=application.email, first_name=application.first_name, last_name=application.last_name, is_active=True)
    user.set_unusable_password()
    user.save()
    member.user = user
    member.save(update_fields=["user", "updated_at"])

    application.member = member
    application.approved_by = actor
    application.approved_at = timezone.now()
    application.save(update_fields=["member", "approved_by", "approved_at", "updated_at"])
    change_application_status(application, MemberApplication.STATUS_APPROVED, actor=actor, applicant_remarks="Your application was approved.")
    change_application_status(application, MemberApplication.STATUS_ACCOUNT_ACTIVATED, actor=actor, applicant_remarks="Your library account is active. Sign in with your Member ID or registered email and verify the email OTP. No password is used.")
    application.activated_at = timezone.now()
    application.save(update_fields=["activated_at", "updated_at"])
    return member, True
