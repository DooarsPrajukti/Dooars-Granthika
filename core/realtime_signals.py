from __future__ import annotations

from django.db.models.signals import post_delete, post_save

from core.realtime import publish_live_update


def _library_id_from_owner_id(owner_id) -> int | None:
    if not owner_id:
        return None
    from accounts.models import Library

    return Library.objects.filter(user_id=owner_id).values_list("id", flat=True).first()


def _classroom_member_ids(classroom) -> list[int]:
    if classroom is None:
        return []
    from portal.models import ClassroomEnrollment, ClassroomTeacherAssignment

    ids = set()
    if getattr(classroom, "teacher_id", None):
        ids.add(classroom.teacher_id)
    ids.update(
        ClassroomTeacherAssignment.objects.filter(classroom_id=classroom.pk).values_list("teacher_id", flat=True)
    )
    ids.update(
        ClassroomEnrollment.objects.filter(classroom_id=classroom.pk).values_list("student_id", flat=True)
    )
    return sorted(ids)


def _broadcast_for_instance(instance, action: str):
    if instance is None:
        return

    model_label = instance._meta.label_lower

    if model_label in (
        "books.book",
        "books.category",
        "books.stockaudit",
    ):
        lib_id = _library_id_from_owner_id(getattr(instance, "owner_id", None))
        if lib_id:
            publish_live_update(lib_id, "books", action, broadcast_portal=True)
        return

    if model_label == "books.bookcopy":
        owner_id = getattr(getattr(instance, "book", None), "owner_id", None)
        lib_id = _library_id_from_owner_id(owner_id)
        if lib_id:
            publish_live_update(lib_id, "books", action, broadcast_portal=True)
        return

    if model_label == "books.stockaudititem":
        owner_id = getattr(getattr(instance, "audit", None), "owner_id", None)
        lib_id = _library_id_from_owner_id(owner_id)
        if lib_id:
            publish_live_update(lib_id, "books", action)
        return

    if model_label == "portal.bookreview":
        owner_id = getattr(getattr(instance, "book", None), "owner_id", None)
        lib_id = _library_id_from_owner_id(owner_id)
        if lib_id:
            publish_live_update(lib_id, "books", action, broadcast_portal=True)
        return

    if model_label == "members.member":
        lib_id = _library_id_from_owner_id(getattr(instance, "owner_id", None))
        if lib_id:
            member_id = instance.pk if action != "deleted" else None
            publish_live_update(lib_id, "members", action, member_id=member_id)
        return

    if model_label in (
        "members.department",
        "members.course",
        "members.academicyear",
        "members.semester",
    ):
        lib_id = _library_id_from_owner_id(getattr(instance, "owner_id", None))
        if lib_id:
            publish_live_update(lib_id, "members", action)
        return

    if model_label in (
        "members.memberapplication",
        "members.memberregistrationrequest",
    ):
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(lib_id, "registrations", action)
        return

    if model_label == "members.memberrenewalrequest":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "registrations",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label in ("transactions.transaction", "transactions.missingbook"):
        lib_id = getattr(instance, "library_id", None) or _library_id_from_owner_id(
            getattr(instance, "owner_id", None)
        )
        if lib_id:
            publish_live_update(
                lib_id,
                "transactions",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label in ("finance.fine", "finance.payment"):
        lib_id = getattr(instance, "library_id", None)
        if not lib_id:
            return
        member_id = None
        if model_label == "finance.fine":
            txn = getattr(instance, "transaction", None)
            member_id = getattr(txn, "member_id", None)
        else:
            fine = getattr(instance, "fine", None)
            txn = getattr(fine, "transaction", None) if fine else None
            member_id = getattr(txn, "member_id", None)
        publish_live_update(lib_id, "finance", action, member_id=member_id)
        return

    if model_label in (
        "finance.income",
        "finance.expense",
        "finance.vendor",
        "finance.bookpurchase",
    ):
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(lib_id, "finance", action)
        return

    if model_label == "portal.bookprebooking":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "prebookings",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label == "portal.bookacquisitionrequest":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "acquisitions",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label == "portal.clearancerequest":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "portal",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label == "portal.classroom":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "classrooms",
                action,
                member_ids=_classroom_member_ids(instance),
            )
        return

    if model_label == "portal.classroomenrollment":
        classroom = getattr(instance, "classroom", None)
        lib_id = getattr(classroom, "library_id", None)
        if lib_id:
            ids = set(_classroom_member_ids(classroom))
            if getattr(instance, "student_id", None):
                ids.add(instance.student_id)
            publish_live_update(lib_id, "classrooms", action, member_ids=sorted(ids))
        return

    if model_label in (
        "portal.studymaterial",
        "portal.classroomsubject",
        "portal.classroomteacherassignment",
        "portal.classroomannouncement",
        "portal.classroomquestion",
        "portal.assignmentsubmission",
        "portal.classroomschedule",
        "portal.classroomresultassessment",
        "portal.classroomresultmark",
    ):
        classroom = getattr(instance, "classroom", None)
        if classroom is None and hasattr(instance, "assessment"):
            classroom = getattr(instance.assessment, "classroom", None)
        lib_id = getattr(classroom, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "classrooms",
                action,
                member_ids=_classroom_member_ids(classroom),
            )
        return

    if model_label == "portal.classroomdiscussioncomment":
        classroom = getattr(getattr(instance, "question", None), "classroom", None)
        lib_id = getattr(classroom, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "classrooms",
                action,
                member_ids=_classroom_member_ids(classroom),
            )
        return

    if model_label == "portal.portalnotification":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(
                lib_id,
                "notifications",
                action,
                member_id=getattr(instance, "member_id", None),
            )
        return

    if model_label == "dashboards.librarynotification":
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(lib_id, "notifications", action)
        return

    if model_label in (
        "subscriptions.subscription",
        "accounts.libraryrulesettings",
        "accounts.membersettings",
        "accounts.appearancesettings",
        "accounts.securitysettings",
        "accounts.notificationsettings",
        "finance.paymentsettings",
    ):
        lib_id = getattr(instance, "library_id", None)
        if lib_id:
            publish_live_update(lib_id, "settings", action, broadcast_portal=True)
        return

    if model_label == "accounts.library" and action != "deleted":
        lib_id = getattr(instance, "pk", None)
        if lib_id:
            publish_live_update(lib_id, "library", action, broadcast_portal=True)


def _on_model_saved(sender, instance, created, **kwargs):
    _broadcast_for_instance(instance, "created" if created else "updated")


def _on_model_deleted(sender, instance, **kwargs):
    _broadcast_for_instance(instance, "deleted")


def connect_realtime_model_signals():
    from django.apps import apps

    watched_models = (
        "books.Book",
        "books.BookCopy",
        "books.Category",
        "books.StockAudit",
        "books.StockAuditItem",
        "members.Member",
        "members.Department",
        "members.Course",
        "members.AcademicYear",
        "members.Semester",
        "members.MemberApplication",
        "members.MemberRegistrationRequest",
        "members.MemberRenewalRequest",
        "transactions.Transaction",
        "transactions.MissingBook",
        "finance.Fine",
        "finance.Payment",
        "finance.Income",
        "finance.Expense",
        "finance.Vendor",
        "finance.BookPurchase",
        "finance.PaymentSettings",
        "portal.BookPreBooking",
        "portal.BookAcquisitionRequest",
        "portal.ClearanceRequest",
        "portal.BookReview",
        "portal.Classroom",
        "portal.ClassroomSubject",
        "portal.ClassroomTeacherAssignment",
        "portal.ClassroomEnrollment",
        "portal.StudyMaterial",
        "portal.ClassroomAnnouncement",
        "portal.ClassroomQuestion",
        "portal.ClassroomDiscussionComment",
        "portal.AssignmentSubmission",
        "portal.ClassroomSchedule",
        "portal.ClassroomResultAssessment",
        "portal.ClassroomResultMark",
        "portal.PortalNotification",
        "dashboards.LibraryNotification",
        "subscriptions.Subscription",
        "accounts.Library",
        "accounts.LibraryRuleSettings",
        "accounts.MemberSettings",
        "accounts.AppearanceSettings",
        "accounts.SecuritySettings",
        "accounts.NotificationSettings",
    )

    for model_path in watched_models:
        try:
            model_cls = apps.get_model(model_path)
        except LookupError:
            continue
        post_save.connect(
            _on_model_saved,
            sender=model_cls,
            dispatch_uid=f"core.realtime.save.{model_path}",
            weak=False,
        )
        post_delete.connect(
            _on_model_deleted,
            sender=model_cls,
            dispatch_uid=f"core.realtime.delete.{model_path}",
            weak=False,
        )
