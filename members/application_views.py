import re
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q, Count
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.models import Library
from core.security import check_rate_limit, get_client_ip, validate_uploaded_image, validate_uploaded_pdf
from .application_service import approve_member_application, change_application_status
from .models import Course, Department, Member, MemberApplication, MemberApplicationDocumentAccessLog, MemberApplicationResponse, MemberApplicationStatusHistory, MemberRegistrationRequest, encrypt_application_identity_document, decrypt_application_identity_document
from subscriptions.features import check_library_quota, company_plans_configured, get_active_plan


def _application_form_context(library, data=None, errors=None):
    return {
        "library": library,
        "data": data or {},
        "errors": errors or {},
    }


def _send_application_update(
    application,
    subject,
    message,
    *,
    attachments=None,
    synchronous=False,
    portal_url="",
    qr_verify_url="",
):
    try:
        from core.email_service import (
            send_basic_email,
            send_basic_email_sync,
            send_email_with_attachments,
            send_email_with_attachments_sync,
        )
        safe_subject = escape(subject)
        safe_message = escape(message).replace("\n", "<br>")
        library_name = escape(application.library.library_name or "Dooars Granthika")
        portal_cta = (
            f'<div style="margin:22px 0 10px;"><a href="{escape(portal_url)}" '
            f'style="display:inline-block;padding:12px 20px;border-radius:9px;background:#0f766e;'
            f'color:#ffffff;text-decoration:none;font-size:14px;font-weight:700;">Sign in to Portal</a></div>'
            if portal_url else ""
        )
        qr_block = (
            f'<p style="margin-top:14px;font-size:13px;line-height:20px;color:#475569;word-break:break-word;">'
            f'<strong>QR verification link:</strong><br/>'
            f'<a style="color:#0f766e;" href="{escape(qr_verify_url)}">{escape(qr_verify_url)}</a></p>'
            if qr_verify_url else ""
        )
        card_note = (
            '<div style="margin:18px 0;padding:14px 16px;border:1px solid #a7f3d0;border-left:4px solid #059669;'
            'border-radius:9px;background:#ecfdf5;color:#065f46;font-size:14px;line-height:22px;">'
            'Your printable <strong>Foldable A5 Digital Library Card PDF</strong> (fold along the center line like a book) is attached to this email.'
            '</div>'
            if attachments else ""
        )
        html_message = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px 12px;background:#f1f5f9;font-family:Arial,Helvetica,sans-serif;color:#172033;-webkit-text-size-adjust:100%;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">
    <tr><td align="center">
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;border-collapse:separate;border-spacing:0;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;overflow:hidden;">
        <tr><td style="padding:26px 32px;background:#0f766e;color:#ffffff;">
          <div style="font-size:12px;line-height:18px;letter-spacing:1.5px;text-transform:uppercase;color:#ccfbf1;">Membership update</div>
          <div style="padding-top:7px;font-size:23px;line-height:30px;font-weight:700;">{library_name}</div>
        </td></tr>
        <tr><td style="padding:30px 32px 34px;">
          <div style="margin:0 0 18px;padding:9px 13px;display:inline-block;border-radius:999px;background:#ecfeff;border:1px solid #a5f3fc;color:#155e75;font-size:13px;line-height:18px;font-weight:700;">{safe_subject}</div>
          <div style="font-size:16px;line-height:27px;color:#334155;">{safe_message}</div>
          {card_note}
          {portal_cta}
          {qr_block}
          <div style="margin-top:26px;padding-top:18px;border-top:1px solid #e2e8f0;font-size:13px;line-height:21px;color:#64748b;">This is an update about your library membership application. Keep your application number for future reference.</div>
        </td></tr>
        <tr><td style="padding:17px 32px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;line-height:19px;color:#64748b;">Sent securely by Dooars Granthika · {library_name}</td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""
        if attachments:
            sender = send_email_with_attachments_sync if synchronous else send_email_with_attachments
            return bool(sender(subject, message, html_message, application.email, attachments=attachments))
        sender = send_basic_email_sync if synchronous else send_basic_email
        return bool(sender(subject, message, html_message, application.email))
    except Exception:
        return False


def member_application_directory(request):
    libraries = Library.objects.filter(rules__is_setup_complete=True).exclude(
        institute_type__in=Library.ACADEMIC_INSTITUTE_TYPES
    ).order_by("library_name")
    query = (request.GET.get("q") or "").strip()
    if query:
        libraries = libraries.filter(Q(library_name__icontains=query) | Q(district__icontains=query) | Q(state__icontains=query))
    return render(request, "members/application_directory.html", {"libraries": libraries[:100], "query": query})


@never_cache
def member_application_register(request, library_code):
    library = get_object_or_404(Library.objects.select_related("user"), library_code__iexact=(library_code or "").strip())
    if library.is_academic_institution:
        messages.error(request, "Self-registration is available only for general libraries. Institutional libraries manage students and teachers through their staff.")
        return redirect("members:application_directory")
    if company_plans_configured() and get_active_plan(library) is None:
        return render(request, "members/application_register.html", {
            **_application_form_context(library),
            "errors": {"form": "This library does not have an active subscription plan. Applications are unavailable right now."},
        }, status=403)
    if request.method != "POST":
        return render(request, "members/application_register.html", _application_form_context(library))

    allowed, wait = check_rate_limit(f"member-application-submit:{get_client_ip(request)}", limit=25, window_seconds=3600)
    if not allowed:
        return render(request, "members/application_register.html", {
            **_application_form_context(library),
            "errors": {"form": f"Too many applications from this network. Please try again in about {max(1, wait // 60)} minute(s)."},
        }, status=429)

    p = request.POST
    errors = {}
    requested_category = (p.get("category") or "general").strip()
    category = "general"
    full_name = " ".join((p.get("full_name") or "").split())
    name_parts = full_name.split(" ", 1)
    first_name, last_name = (name_parts[0], name_parts[1] if len(name_parts) > 1 else "") if name_parts else ("", "")
    email = (p.get("email") or "").strip().lower()
    phone = re.sub(r"\D", "", p.get("phone") or "")
    dob_raw = (p.get("date_of_birth") or "").strip()
    id_type = (p.get("id_type") or "").strip()
    if requested_category not in {"", "general"}:
        errors["category"] = "Public self-registration is available for General Members only. Students and Teachers are registered by institutional staff."
    if not full_name:
        errors["full_name"] = "Full name is required."
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        errors["email"] = "Enter a valid email address."
    if len(phone) != 10:
        errors["phone"] = "Enter a valid 10-digit phone number."
    try:
        dob = date.fromisoformat(dob_raw)
        if dob >= date.today():
            errors["date_of_birth"] = "Date of birth must be in the past."
    except ValueError:
        dob = None
        errors["date_of_birth"] = "Enter a valid date of birth."
    valid_id_types = {value for value, _ in MemberApplication.ID_TYPE_CHOICES}
    if id_type not in valid_id_types:
        errors["id_type"] = "Choose a government-issued ID type."
    if p.get("identity_consent") != "on":
        errors["identity_consent"] = "Consent is required to securely store and review the identity document."
    photo = photo_mime = identity = identity_mime = None
    try:
        photo, photo_mime = validate_uploaded_image(request.FILES.get("photo"), max_bytes=2 * 1024 * 1024)
    except ValueError as exc:
        errors["photo"] = str(exc)
    id_file = request.FILES.get("identity_document")
    if id_file:
        try:
            if (id_file.name or "").lower().endswith(".pdf"):
                identity, identity_mime = validate_uploaded_pdf(id_file, max_bytes=5 * 1024 * 1024)
            else:
                identity, identity_mime = validate_uploaded_image(id_file, max_bytes=5 * 1024 * 1024)
        except ValueError as exc:
            errors["identity_document"] = str(exc)
    else:
        errors["identity_document"] = "Upload one government-issued identity document."

    if email and (
        Member.objects.filter(owner=library.user, email__iexact=email)
        .exclude(registration_request__status=MemberRegistrationRequest.STATUS_REJECTED)
        .exists()
        or MemberApplication.objects.filter(library=library, email__iexact=email)
        .exclude(status=MemberApplication.STATUS_REJECTED)
        .exists()
    ):
        errors["email"] = "An account or application with this email already exists in this institution."
    if errors:
        return render(request, "members/application_register.html", _application_form_context(library, p, errors))

    try:
        slot_available, _ = check_library_quota(library, "members", 1)
        initial_status = (
            MemberApplication.STATUS_SUBMITTED
            if slot_available else MemberApplication.STATUS_WAITING_LIST
        )
        with transaction.atomic():
            application = MemberApplication.objects.create(
                library=library,
                category=category,
                first_name=first_name,
                last_name=last_name,
                email=email,
                phone=phone,
                date_of_birth=dob,
                photo=photo,
                photo_mime_type=photo_mime,
                id_type=id_type,
                identity_document=encrypt_application_identity_document(identity),
                identity_document_mime_type=identity_mime,
                identity_document_name=(re.sub(r"[^A-Za-z0-9._-]", "_", (id_file.name or "identity-document").split("/")[-1].split("\\\\")[-1]) or "identity-document")[:180],
                identity_consent=True,
                department=None,
                class_course=None,
                status=initial_status,
            )
            MemberApplicationStatusHistory.objects.create(application=application, new_status=initial_status, applicant_remarks="Application submitted.")
    except IntegrityError:
        errors["email"] = "An application with this email is already being reviewed by this institution."
        return render(request, "members/application_register.html", _application_form_context(library, p, errors))

    _send_application_update(application, "Application received", f"We received application {application.application_number} for {library.library_name}. Current status: Submitted.")
    try:
        from core.realtime import publish_live_update
        from dashboards.models import LibraryNotification
        from dashboards.services import create_library_notification
        create_library_notification(
            library,
            f"New member application: {application.full_name}",
            f"{application.full_name} submitted application {application.application_number} ({application.get_category_display()}).",
            notif_type=LibraryNotification.TYPE_APPLICATION,
            link_url=reverse("members:member_application_detail", args=[application.pk]),
        )
        publish_live_update(library.pk, "registrations", "created")
    except Exception:
        pass
    return render(request, "members/application_submitted.html", {"application": application, "library": library})


@never_cache
def application_tracking(request):
    if request.method == "POST":
        request.session.pop("member_application_tracking_id", None)
        ip = get_client_ip(request)
        allowed, wait = check_rate_limit(
            f"member-application-track:{ip}", limit=12, window_seconds=900
        )
        if not allowed:
            messages.error(request, f"Too many attempts. Try again in about {max(1, wait // 60)} minute(s).")
            return redirect("members:application_tracking")

        app_number = (request.POST.get("application_number") or "").strip().upper()[:24]
        phone = re.sub(r"\D", "", request.POST.get("phone") or "")
        if len(phone) == 12 and phone.startswith("91"):
            phone = phone[2:]
        elif len(phone) == 11 and phone.startswith("0"):
            phone = phone[1:]
        if len(phone) != 10:
            phone = ""
        application = None
        if app_number and len(phone) == 10:
            application = MemberApplication.objects.filter(
                application_number__iexact=app_number,
                phone=phone,
            ).first()
        if application:
            request.session["member_application_tracking_id"] = application.pk
            request.session.set_expiry(900)
            return redirect("members:application_tracking_dashboard")
        messages.error(request, "Application number or registered phone number did not match.")
        return redirect("members:application_tracking")
    return render(request, "members/application_tracking_login.html")


@never_cache
def application_tracking_dashboard(request):
    application_id = request.session.get("member_application_tracking_id")
    if not application_id:
        return redirect("members:application_tracking")
    application = get_object_or_404(MemberApplication.objects.select_related("library", "department", "class_course"), pk=application_id)
    history = application.status_history.all()
    return render(request, "members/application_tracking_dashboard.html", {
        "application": application,
        "history": history,
        "responses": application.responses.all(),
    })


@require_POST
@never_cache
def application_submit_information(request, pk):
    application_id = request.session.get("member_application_tracking_id")
    if not application_id or str(application_id) != str(pk):
        raise Http404
    application = get_object_or_404(
        MemberApplication.objects.select_related("library"),
        pk=pk,
        status=MemberApplication.STATUS_INFORMATION_REQUIRED,
    )
    response = " ".join((request.POST.get("response") or "").split())
    uploaded = request.FILES.get("attachment")
    errors = []

    if len(response) > 4000:
        errors.append("Your response must be 4,000 characters or fewer.")
    if not response and uploaded is None:
        errors.append("Write a response or attach the requested document.")

    attachment_bytes = None
    attachment_mime = ""
    attachment_name = ""
    if uploaded is not None:
        if uploaded.size > 5 * 1024 * 1024:
            errors.append("The attachment must be 5 MB or smaller.")
        else:
            try:
                extension = (uploaded.name or "").lower().rsplit(".", 1)[-1]
                if extension not in {"pdf", "jpg", "jpeg", "png", "webp"}:
                    raise ValueError("Upload a PDF, JPG, PNG or WebP document.")
                if extension == "pdf":
                    attachment_bytes, attachment_mime = validate_uploaded_pdf(
                        uploaded, max_bytes=5 * 1024 * 1024
                    )
                else:
                    attachment_bytes, attachment_mime = validate_uploaded_image(
                        uploaded, max_bytes=5 * 1024 * 1024
                    )
                attachment_name = re.sub(
                    r"[^A-Za-z0-9._-]",
                    "_",
                    (uploaded.name or "supporting-document").replace("\\", "/").rsplit("/", 1)[-1],
                )[:180] or "supporting-document"
            except ValueError as exc:
                errors.append(str(exc))

    if errors:
        for error in errors:
            messages.error(request, error)
    else:
        with transaction.atomic():
            MemberApplicationResponse.objects.create(
                application=application,
                message=response,
                attachment=attachment_bytes,
                attachment_name=attachment_name,
                attachment_mime_type=attachment_mime,
            )
            change_application_status(
                application,
                MemberApplication.STATUS_RESPONSE_RECEIVED,
                applicant_remarks="Applicant response submitted for review.",
            )

        _send_application_update(application, "Application information received", f"We received your response for application {application.application_number} and it is awaiting review.")
        try:
            from core.realtime import publish_live_update
            from dashboards.services import create_library_notification
            from dashboards.models import LibraryNotification
            create_library_notification(
                application.library,
                f"Applicant replied: {application.application_number}",
                f"{application.full_name} sent a response to the information request.",
                notif_type=LibraryNotification.TYPE_APPLICATION,
                link_url=reverse("members:member_application_detail", args=[application.pk]),
            )
            publish_live_update(application.library_id, "registrations", "status_changed")
        except Exception:
            pass
        messages.success(request, "Your response was submitted for review.")
    return redirect("members:application_tracking_dashboard")


def _application_admin_library(request):
    return getattr(request.user, "library", None)


@login_required
def member_applications_list(request):
    library = _application_admin_library(request)
    if library is None:
        messages.error(request, "A library administrator account is required.")
        return redirect("accounts:signin")
    is_academic = library.is_academic_institution
    allowed_categories = library.allowed_member_roles
    allowed_codes = set(library.allowed_role_codes)

    base_qs = MemberApplication.objects.filter(
        library=library,
        category__in=allowed_codes,
    )
    qs = base_qs.select_related("department", "class_course", "reviewed_by")
    status = request.GET.get("status", "")
    category = request.GET.get("category", "")
    query = (request.GET.get("q") or "").strip()
    if status in dict(MemberApplication.STATUS_CHOICES):
        qs = qs.filter(status=status)
    if category in allowed_codes:
        qs = qs.filter(category=category)
    else:
        category = ""
    if query:
        qs = qs.filter(Q(application_number__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query) | Q(phone__icontains=query) | Q(email__icontains=query))
    department_filter = request.GET.get("department", "") if is_academic else ""
    class_filter = request.GET.get("class_course", "") if is_academic else ""
    submitted_after = request.GET.get("submitted_after", "")
    submitted_before = request.GET.get("submitted_before", "")
    if is_academic and department_filter.isdigit():
        qs = qs.filter(department_id=department_filter)
    if is_academic and class_filter.isdigit():
        qs = qs.filter(class_course_id=class_filter)
    try:
        submitted_after = date.fromisoformat(submitted_after).isoformat() if submitted_after else ""
    except ValueError:
        submitted_after = ""
    try:
        submitted_before = date.fromisoformat(submitted_before).isoformat() if submitted_before else ""
    except ValueError:
        submitted_before = ""
    if submitted_after:
        qs = qs.filter(submitted_at__date__gte=submitted_after)
    if submitted_before:
        qs = qs.filter(submitted_at__date__lte=submitted_before)
    counts = {key: base_qs.filter(status=key).count() for key, _ in MemberApplication.STATUS_CHOICES}
    status_rows = [(key, label, counts[key]) for key, label in MemberApplication.STATUS_CHOICES]
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "members/applications_list.html", {
        "page_obj": page,
        "applications": page.object_list,
        "counts": counts,
        "status_rows": status_rows,
        "status_filter": status,
        "category_filter": category,
        "query": query,
        "is_academic": is_academic,
        "categories": allowed_categories,
        "statuses": MemberApplication.STATUS_CHOICES,
        "departments": Department.objects.filter(owner=library.user) if is_academic else Department.objects.none(),
        "classes": Course.objects.filter(owner=library.user) if is_academic else Course.objects.none(),
        "department_filter": department_filter,
        "class_filter": class_filter,
        "submitted_after": submitted_after,
        "submitted_before": submitted_before,
    })


@login_required
def member_application_detail(request, pk):
    library = _application_admin_library(request)
    application = get_object_or_404(MemberApplication.objects.select_related("department", "class_course", "reviewed_by", "approved_by", "member"), pk=pk, library=library)
    return render(request, "members/application_detail.html", {
        "application": application,
        "history": application.status_history.select_related("changed_by"),
        "responses": application.responses.all(),
    })


@login_required
def member_application_response_attachment(request, pk, response_id):
    library = _application_admin_library(request)
    application = get_object_or_404(MemberApplication, pk=pk, library=library)
    response = get_object_or_404(
        MemberApplicationResponse,
        pk=response_id,
        application=application,
    )
    if not response.attachment:
        raise Http404

    MemberApplicationDocumentAccessLog.objects.create(
        application=application,
        accessed_by=request.user,
        document_kind="response",
        ip_address=get_client_ip(request) or None,
    )
    result = HttpResponse(
        bytes(response.attachment),
        content_type=response.attachment_mime_type or "application/octet-stream",
    )
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", response.attachment_name) or "application-response"
    result["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    result["Cache-Control"] = "private, no-store"
    result["X-Content-Type-Options"] = "nosniff"
    return result


@login_required
def member_application_identity_document(request, pk):
    library = _application_admin_library(request)
    application = get_object_or_404(MemberApplication, pk=pk, library=library)
    if not application.identity_document:
        return HttpResponse("This identity document has reached its retention expiry.", status=410, content_type="text/plain")
    MemberApplicationDocumentAccessLog.objects.create(application=application, accessed_by=request.user, document_kind="identity", ip_address=get_client_ip(request) or None)
    response = HttpResponse(decrypt_application_identity_document(application.identity_document), content_type=application.identity_document_mime_type)
    response["Content-Disposition"] = f'inline; filename="{application.identity_document_name.replace(chr(34), "")}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def member_application_photo(request, pk):
    library = _application_admin_library(request)
    application = get_object_or_404(MemberApplication, pk=pk, library=library)
    MemberApplicationDocumentAccessLog.objects.create(application=application, accessed_by=request.user, document_kind="photo", ip_address=get_client_ip(request) or None)
    response = HttpResponse(bytes(application.photo), content_type=application.photo_mime_type)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_POST
@login_required
def member_application_action(request, pk):
    library = _application_admin_library(request)
    application = get_object_or_404(MemberApplication, pk=pk, library=library)
    action = (request.POST.get("action") or "").strip()
    visible = (request.POST.get("applicant_remarks") or "").strip()[:2000]
    internal = (request.POST.get("internal_remarks") or "").strip()[:4000]
    target_map = {"review": MemberApplication.STATUS_UNDER_REVIEW, "verify_id": MemberApplication.STATUS_ID_VERIFICATION, "verify_documents": MemberApplication.STATUS_DOCUMENT_VERIFICATION}
    allowed_actions = {
        MemberApplication.STATUS_SUBMITTED: {"review", "reject"},
        MemberApplication.STATUS_WAITING_LIST: {"review", "reject"},
        MemberApplication.STATUS_UNDER_REVIEW: {"verify_id", "reject"},
        MemberApplication.STATUS_ID_VERIFICATION: {"verify_documents", "request_info", "reject"},
        MemberApplication.STATUS_INFORMATION_REQUIRED: {"reject"},
        MemberApplication.STATUS_RESPONSE_RECEIVED: {"verify_documents", "request_info", "reject"},
        MemberApplication.STATUS_DOCUMENT_VERIFICATION: {"approve", "reject"},
    }
    try:
        if action not in allowed_actions.get(application.status, set()):
            raise ValueError("Complete the current review step before continuing.")
        if action == "approve":
            member, created = approve_member_application(application, actor=request.user)
            if created:
                from .onboarding_service import build_member_card_package
                pdf_bytes, filename, verify_url, login_url = build_member_card_package(
                    member, library=library, request=request
                )
                login_id = getattr(getattr(member, "user", None), "username", None) or member.member_id
                email_ok = _send_application_update(
                    application,
                    f"Membership Confirmed, Login ID & Digital Library Card — {library.library_name or 'Dooars Granthika'}",
                    (
                        f"Your application {application.application_number} was approved.\n\n"
                        f"Login ID / Member ID: {login_id}\n"
                        f"Library: {library.library_name} ({library.library_code})\n"
                        f"Sign in at {login_url} with your Member ID ({login_id}) or registered email and verify the email OTP. "
                        f"No password is needed.\n\n"
                        f"Your foldable Landscape A5 Digital Library Card PDF is attached to this email."
                    ),
                    attachments=[(filename, pdf_bytes, "application/pdf")],
                    synchronous=True,
                    portal_url=login_url,
                    qr_verify_url=verify_url,
                )
                if not email_ok:
                    messages.warning(request, f"Account created ({login_id}), but the confirmation & library card email could not be sent to {application.email}.")
                try:
                    from portal.services import create_portal_notification
                    create_portal_notification(
                        library=library,
                        member=member,
                        title="Membership application approved",
                        message="Your account is active. Sign in with your Member ID or registered email and verify the email OTP. No password is used.",
                        link_url=reverse("accounts:signin"),
                    )
                except Exception:
                    pass
            messages.success(request, "Application approved and account created." if created else "This application was already approved.")
        elif action == "reject":
            if len(visible) < 5:
                raise ValueError("Provide a rejection reason for the applicant.")
            application.rejection_reason = visible
            application.save(update_fields=["rejection_reason", "updated_at"])
            change_application_status(application, MemberApplication.STATUS_REJECTED, actor=request.user, applicant_remarks=visible, internal_remarks=internal)
            _send_application_update(application, "Application decision", f"Application {application.application_number} was rejected. Reason: {visible}")
            messages.success(request, "Application rejected.")
        elif action == "request_info":
            if len(visible) < 5:
                raise ValueError("Explain what information the applicant needs to provide.")
            application.information_request = visible
            application.save(update_fields=["information_request", "updated_at"])
            change_application_status(application, MemberApplication.STATUS_INFORMATION_REQUIRED, actor=request.user, applicant_remarks=visible, internal_remarks=internal)
            _send_application_update(application, "Information needed for your application", f"Application {application.application_number} needs more information: {visible}")
            messages.success(request, "Additional information requested.")
        elif action in target_map:
            change_application_status(application, target_map[action], actor=request.user, applicant_remarks=visible, internal_remarks=internal)
            _send_application_update(application, "Application status updated", f"Application {application.application_number} status: {dict(MemberApplication.STATUS_CHOICES)[target_map[action]]}. {visible}")
            messages.success(request, "Application status updated.")
        else:
            raise ValueError("Choose a valid application action.")
    except (ValueError, IntegrityError) as exc:
        if (
            isinstance(exc, ValueError)
            and str(exc).startswith("Member limit reached")
            and application.status not in (
                MemberApplication.STATUS_WAITING_LIST,
                MemberApplication.STATUS_REJECTED,
                MemberApplication.STATUS_ACCOUNT_ACTIVATED,
            )
        ):
            change_application_status(
                application,
                MemberApplication.STATUS_WAITING_LIST,
                actor=request.user,
                applicant_remarks="All membership slots are currently occupied. This application has been added to the waiting list.",
            )
        messages.error(request, str(exc))
    else:
        try:
            from core.realtime import publish_live_update
            publish_live_update(library.pk, "registrations", "status_changed")
        except Exception:
            pass
    return redirect("members:member_application_detail", pk=pk)
