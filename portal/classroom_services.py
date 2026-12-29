"""
portal/classroom_services.py
============================
Centralized business logic for the Enhanced Classroom Module:
  - Multi-Teacher + Subject authorization
  - Study Material search/filter helpers
  - Class Schedule (Online vs Physical) status & Daily/Weekly grouping
  - Bulk Excel Result template generation, strict validation preview, atomic save & audit logging
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import calendar as py_calendar
import io
import re
from typing import Optional

from django.db import transaction as db_transaction
from django.db.models import Q
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import (
    AssignmentSubmission,
    Classroom,
    ClassroomAttendanceHistory,
    ClassroomAttendancePolicy,
    ClassroomAttendanceRecord,
    ClassroomAttendanceSession,
    ClassroomEnrollment,
    ClassroomResultAssessment,
    ClassroomResultAuditLog,
    ClassroomResultMark,
    ClassroomResultSubject,
    ClassroomSchedule,
    ClassroomSubject,
    ClassroomTeacherAssignment,
    ClassroomTopic,
    StudyMaterial,
)


def _safe_xl(val) -> str:
    s = "" if val is None else str(val)
    return ("'" + s) if s and s[0] in ("=", "+", "-", "@", "\t", "\r") else s


# ─────────────────────────────────────────────────────────────────────────────
# 1. Multi-Teacher & Subject Authorization
# ─────────────────────────────────────────────────────────────────────────────

def ensure_classroom_default_subject(classroom: Classroom) -> Optional[ClassroomSubject]:
    """Ensure legacy `classroom.subject` text has a ClassroomSubject + teacher link when helpful."""
    raw = " ".join((classroom.subject or "").split())
    if not raw:
        return classroom.subjects.first()
    subj, _ = ClassroomSubject.objects.get_or_create(
        classroom=classroom,
        name=raw[:120],
        defaults={"library": classroom.library},
    )
    if classroom.teacher_id and not ClassroomTeacherAssignment.objects.filter(
        classroom=classroom, teacher_id=classroom.teacher_id
    ).exists():
        ClassroomTeacherAssignment.objects.get_or_create(
            classroom=classroom,
            teacher_id=classroom.teacher_id,
            subject=subj,
            defaults={"is_class_teacher": True},
        )
    return subj


def get_teacher_classrooms_queryset(library, teacher):
    """All classrooms in *library* where *teacher* is primary teacher or assigned co-teacher."""
    return (
        Classroom.objects.filter(library=library)
        .filter(Q(teacher=teacher) | Q(teacher_assignments__teacher=teacher))
        .distinct()
        .order_by("-created_at")
    )


def get_classroom_role_flags(classroom: Classroom, member=None, is_admin: bool = False) -> dict:
    """
    Identify whether *actor* is the Classroom Creator and whether they may manage
    teacher assignments. Assigned Teachers (even full co-teachers) CANNOT assign
    or remove other teachers.
    """
    is_creator = bool((not is_admin) and member is not None and classroom.teacher_id == member.pk)
    can_manage_teachers = bool(is_admin or is_creator)
    return {
        "is_creator": is_creator,
        "can_manage_teachers": can_manage_teachers,
    }


def get_classroom_teachers_overview(classroom: Classroom) -> dict:
    """
    Group Creator and deduplicated Assigned Teachers with roles, subjects,
    profile metadata, and assignment timestamps for the Teachers Section.
    """
    rows = list(
        classroom.teacher_assignments
        .select_related("teacher", "teacher__department", "subject", "assigned_by")
        .order_by("-is_class_teacher", "teacher__first_name", "teacher__last_name", "subject__name")
    )
    grouped: dict[int, dict] = {}
    creator_subject_assignments = []
    for row in rows:
        if row.teacher_id == classroom.teacher_id:
            if row.subject is not None:
                creator_subject_assignments.append({"id": row.pk, "subject": row.subject})
            continue
        entry = grouped.get(row.teacher_id)
        if entry is None:
            entry = {
                "teacher": row.teacher,
                "primary_assignment_id": row.pk,
                "is_class_teacher": bool(row.is_class_teacher),
                "has_full_access": bool(row.is_class_teacher and row.subject_id is None),
                "subjects": [],
                "subject_assignments": [],
                "assigned_at": row.assigned_at,
                "assigned_by": row.assigned_by,
            }
            grouped[row.teacher_id] = entry
        else:
            if row.is_class_teacher:
                entry["is_class_teacher"] = True
            if row.is_class_teacher and row.subject_id is None:
                entry["has_full_access"] = True
                entry["primary_assignment_id"] = row.pk
            if row.assigned_at and (entry["assigned_at"] is None or row.assigned_at < entry["assigned_at"]):
                entry["assigned_at"] = row.assigned_at
        if row.subject is not None:
            entry["subjects"].append(row.subject)
            entry["subject_assignments"].append({"id": row.pk, "subject": row.subject})

    assigned_list = list(grouped.values())
    return {
        "creator": classroom.teacher,
        "creator_subject_assignments": creator_subject_assignments,
        "assigned_teachers": assigned_list,
        "assigned_count": len(assigned_list),
        "total_count": 1 + len(assigned_list),
    }


def available_teachers_for_add_qs(library, classroom: Classroom, search_q: str = ""):
    """Active teachers in the same institution not already creator or assigned to *classroom*."""
    from members.models import Member

    assigned_ids = set(
        ClassroomTeacherAssignment.objects.filter(classroom=classroom).values_list("teacher_id", flat=True)
    )
    if classroom.teacher_id:
        assigned_ids.add(classroom.teacher_id)

    qs = (
        Member.objects.filter(owner=library.user, role="teacher", status="active")
        .exclude(pk__in=assigned_ids)
        .select_related("department")
        .order_by("first_name", "last_name")
    )
    clean_q = " ".join((search_q or "").split())
    if clean_q:
        qs = qs.filter(
            Q(first_name__icontains=clean_q)
            | Q(last_name__icontains=clean_q)
            | Q(email__icontains=clean_q)
            | Q(member_id__icontains=clean_q)
            | Q(specialization__icontains=clean_q)
            | Q(department__name__icontains=clean_q)
        )
    return qs


def get_actor_subject_scope(classroom: Classroom, member=None, is_admin: bool = False):
    """
    Return (is_full_manager, allowed_subject_ids, assigned_subjects_qs).
    - Institution Admin always has full access to all subjects in their library's classrooms.
    - Classroom Creator with `is_class_teacher=True` (or no delegated co-teachers) retains full access.
    - Assigned Co-Teacher with explicit `is_class_teacher=True` and `subject=None` has full operational access.
    - Subject Teacher has strict access ONLY to their assigned ClassroomSubject PKs.
    """
    all_subjects = classroom.subjects.order_by("name")
    if is_admin:
        return True, None, all_subjects

    if member is None:
        return False, set(), ClassroomSubject.objects.none()

    assignments = list(
        ClassroomTeacherAssignment.objects.filter(classroom=classroom, teacher=member).select_related("subject")
    )
    is_creator = classroom.teacher_id == member.pk
    has_unscoped_class_teacher = any(
        a.is_class_teacher and (a.subject_id is None or is_creator) for a in assignments
    )
    other_teachers_exist = ClassroomTeacherAssignment.objects.filter(classroom=classroom).exclude(teacher=member).exists()

    if has_unscoped_class_teacher or (is_creator and not other_teachers_exist):
        return True, None, all_subjects

    allowed_ids = {a.subject_id for a in assignments if a.subject_id is not None}
    if not allowed_ids and is_creator:
        # Creator without explicit subject assignment retains access if no assignments exist
        if not assignments:
            return True, None, all_subjects

    return False, allowed_ids, all_subjects.filter(pk__in=allowed_ids)


def teacher_can_manage_subject(
    classroom: Classroom,
    classroom_subject: Optional[ClassroomSubject],
    member=None,
    is_admin: bool = False,
) -> bool:
    is_full, allowed_ids, _ = get_actor_subject_scope(classroom, member=member, is_admin=is_admin)
    if is_full:
        return True
    if classroom_subject is None:
        return False
    return classroom_subject.pk in allowed_ids


# ─────────────────────────────────────────────────────────────────────────────
# 2. Assignment Status Helper
# ─────────────────────────────────────────────────────────────────────────────

def compute_assignment_status(material: StudyMaterial, submission: Optional[AssignmentSubmission]) -> tuple[str, str]:
    """Return (status_code, status_label) for a student's assignment."""
    from django.utils import timezone

    if submission is not None:
        mapping = {
            AssignmentSubmission.STATUS_EVALUATED: ("evaluated", "Evaluated"),
            AssignmentSubmission.STATUS_UNDER_REVIEW: ("under_review", "Under Review"),
            AssignmentSubmission.STATUS_SUBMITTED: ("submitted", "Submitted"),
        }
        return mapping.get(submission.status, ("submitted", "Submitted"))

    if material.deadline and timezone.now() > material.deadline:
        return "overdue", "Overdue"
    return "pending", "Pending"


# ─────────────────────────────────────────────────────────────────────────────
# 3. Class Schedule Helper (Daily & Weekly Views)
# ─────────────────────────────────────────────────────────────────────────────

def _build_schedule_calendar_grid(all_items: list[ClassroomSchedule], *, library, ref_date_str: str = "") -> dict:
    """Build monthly Sunday-Saturday calendar grid shared by Student & Teacher schedule views."""
    from django.utils import timezone
    try:
        from transactions.models import _get_library_tz
        tz = _get_library_tz(library)
    except Exception:
        tz = timezone.get_current_timezone()

    today_local = timezone.localtime(timezone.now(), tz).date()
    ref_date = today_local
    if ref_date_str:
        try:
            ref_date = date.fromisoformat(ref_date_str.strip())
        except ValueError:
            ref_date = today_local

    schedules_by_date: dict[date, list[ClassroomSchedule]] = {}
    for sc in all_items:
        schedules_by_date.setdefault(sc.class_date, []).append(sc)

    cal = py_calendar.Calendar(firstweekday=6)
    month_dates = cal.monthdatescalendar(ref_date.year, ref_date.month)
    calendar_weeks = []
    for week in month_dates:
        week_cells = []
        for day_dt in week:
            week_cells.append(
                {
                    "date": day_dt,
                    "day_num": day_dt.day,
                    "in_month": day_dt.month == ref_date.month,
                    "is_today": day_dt == today_local,
                    "is_selected": day_dt == ref_date,
                    "schedules": schedules_by_date.get(day_dt, []),
                }
            )
        calendar_weeks.append(week_cells)

    first_of_month = date(ref_date.year, ref_date.month, 1)
    prev_month_last = first_of_month - timedelta(days=1)
    prev_month_date = date(prev_month_last.year, prev_month_last.month, 1)
    next_month_first = (first_of_month + timedelta(days=32)).replace(day=1)

    return {
        "ref_date": ref_date,
        "today_local": today_local,
        "calendar_weeks": calendar_weeks,
        "calendar_month_label": ref_date.strftime("%B %Y"),
        "prev_month_str": prev_month_date.isoformat(),
        "next_month_str": next_month_first.isoformat(),
        "weekday_headers": ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
    }


def get_classroom_schedule_views(
    classroom: Classroom,
    view_mode: str = "daily",
    ref_date_str: str = "",
    subject_id: str = "",
):
    all_qs = classroom.schedules.select_related("subject", "teacher", "classroom").order_by("class_date", "start_time")
    clean_subj = str(subject_id or "").strip()
    if clean_subj.isdigit():
        all_qs = all_qs.filter(subject_id=int(clean_subj))

    all_items = list(all_qs)
    cal_ctx = _build_schedule_calendar_grid(all_items, library=classroom.library, ref_date_str=ref_date_str)
    ref_date = cal_ctx["ref_date"]

    week_start = ref_date - timedelta(days=ref_date.weekday())
    week_end = week_start + timedelta(days=6)

    daily_schedules = [sc for sc in all_items if sc.class_date == ref_date]
    weekly_schedules = [sc for sc in all_items if week_start <= sc.class_date <= week_end]
    upcoming_schedules = [
        sc for sc in all_items
        if sc.effective_status in (ClassroomSchedule.STATUS_UPCOMING, ClassroomSchedule.STATUS_ONGOING)
    ]
    previous_schedules = [
        sc for sc in reversed(all_items)
        if sc.effective_status in (ClassroomSchedule.STATUS_COMPLETED, ClassroomSchedule.STATUS_CANCELLED)
    ]

    return {
        "view_mode": "weekly" if view_mode == "weekly" else "daily",
        **cal_ctx,
        "week_start": week_start,
        "week_end": week_end,
        "subject_id": clean_subj,
        "daily_schedules": daily_schedules,
        "weekly_schedules": weekly_schedules,
        "upcoming_schedules": upcoming_schedules[:12],
        "previous_schedules": previous_schedules[:12],
        "all_schedules": all_items,
    }


def get_teacher_schedule_views(
    classroom: Classroom,
    *,
    period: str = "all",
    filter_date: str = "",
    filter_subject: str = "",
    filter_status: str = "",
    ref_date_str: str = "",
):
    """Build monthly interactive calendar + Upcoming/Previous split & filtered schedule list for Teachers."""
    items = list(
        classroom.schedules.select_related("subject", "teacher", "classroom")
        .order_by("class_date", "start_time")
    )
    cal_ctx = _build_schedule_calendar_grid(
        items,
        library=classroom.library,
        ref_date_str=(ref_date_str or filter_date or ""),
    )
    upcoming_items = [
        sc for sc in items
        if sc.effective_status in (ClassroomSchedule.STATUS_UPCOMING, ClassroomSchedule.STATUS_ONGOING)
    ]
    previous_items = [
        sc for sc in reversed(items)
        if sc.effective_status in (ClassroomSchedule.STATUS_COMPLETED, ClassroomSchedule.STATUS_CANCELLED)
    ]

    clean_period = period if period in ("all", "upcoming", "previous") else "all"
    if clean_period == "upcoming":
        working = list(upcoming_items)
    elif clean_period == "previous":
        working = list(previous_items)
    else:
        working = list(items)

    parsed_date = None
    if filter_date:
        try:
            parsed_date = date.fromisoformat(filter_date.strip())
        except ValueError:
            parsed_date = None
    if parsed_date is not None:
        working = [sc for sc in working if sc.class_date == parsed_date]

    clean_subj = str(filter_subject or "").strip()
    if clean_subj.isdigit():
        subj_pk = int(clean_subj)
        working = [sc for sc in working if sc.subject_id == subj_pk]

    clean_status = str(filter_status or "").strip().lower()
    if clean_status in (
        ClassroomSchedule.STATUS_UPCOMING,
        ClassroomSchedule.STATUS_ONGOING,
        ClassroomSchedule.STATUS_COMPLETED,
        ClassroomSchedule.STATUS_CANCELLED,
    ):
        working = [sc for sc in working if sc.effective_status == clean_status]

    return {
        **cal_ctx,
        "schedules": working,
        "total_count": len(items),
        "upcoming_count": len(upcoming_items),
        "previous_count": len(previous_items),
        "period": clean_period,
        "filter_date": parsed_date.isoformat() if parsed_date else "",
        "filter_subject": clean_subj if clean_subj.isdigit() else "",
        "filter_status": clean_status,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 4. Grading & Student Result Breakdown
# ─────────────────────────────────────────────────────────────────────────────

def compute_grade(percentage: Decimal) -> str:
    pct = float(percentage)
    if pct >= 90:
        return "A+"
    if pct >= 80:
        return "A"
    if pct >= 70:
        return "B+"
    if pct >= 60:
        return "B"
    if pct >= 50:
        return "C"
    if pct >= 40:
        return "D"
    return "F"


def build_student_result_card(assessment: ClassroomResultAssessment, student) -> dict:
    """Compute per-student result summary strictly from stored ClassroomResultMark rows."""
    res_subjects = list(assessment.subjects.select_related("classroom_subject").order_by("classroom_subject__name"))
    marks_by_sub = {
        m.result_subject_id: m
        for m in assessment.marks.filter(student=student).select_related("result_subject")
    }

    subject_rows = []
    total_obtained = Decimal("0.00")
    total_max = Decimal("0.00")
    missing_count = 0
    failed_any = False

    for rs in res_subjects:
        mark_obj = marks_by_sub.get(rs.pk)
        obtained = mark_obj.marks_obtained if mark_obj else None
        total_max += rs.max_marks
        if obtained is None:
            missing_count += 1
            passed_sub = None
        else:
            total_obtained += obtained
            passed_sub = obtained >= rs.passing_marks
            if not passed_sub:
                failed_any = True

        subject_rows.append({
            "subject_name": rs.classroom_subject.name,
            "subject_code": rs.classroom_subject.code,
            "max_marks": rs.max_marks,
            "passing_marks": rs.passing_marks,
            "marks_obtained": obtained,
            "remarks": mark_obj.remarks if mark_obj else "",
            "passed": passed_sub,
        })

    percentage = ((total_obtained / total_max) * Decimal("100")).quantize(Decimal("0.01")) if total_max > 0 else Decimal("0.00")
    if missing_count == len(res_subjects) and len(res_subjects) > 0:
        pass_status = "Pending"
        grade = "—"
    elif missing_count > 0:
        pass_status = "Fail" if failed_any else "Incomplete"
        grade = compute_grade(percentage) if not failed_any else "F"
    else:
        pass_status = "Fail" if failed_any else "Pass"
        grade = "F" if failed_any else compute_grade(percentage)

    return {
        "assessment": assessment,
        "subject_rows": subject_rows,
        "total_obtained": total_obtained,
        "total_max": total_max,
        "percentage": percentage,
        "grade": grade,
        "pass_status": pass_status,
        "missing_count": missing_count,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 5. Dynamic Excel Template & Strict Multi-Teacher Upload Validation
# ─────────────────────────────────────────────────────────────────────────────

_META_PATTERN = re.compile(r"\[ASSESSMENT:(\d+)\|CLASSROOM:(\d+)\]")
_SUB_COL_PATTERN = re.compile(r"\[SUB:(\d+)\]")


def generate_result_excel_bytes(assessment: ClassroomResultAssessment) -> bytes:
    """
    Generate dynamic Excel template pre-populated with enrolled Classroom students
    and selected subject columns (marks cells left blank).
    """
    classroom = assessment.classroom
    library = assessment.library
    res_subjects = list(assessment.subjects.select_related("classroom_subject").order_by("classroom_subject__name"))
    enrollments = list(
        ClassroomEnrollment.objects.filter(classroom=classroom)
        .select_related("student")
        .order_by("student__roll_number", "student__first_name", "student__last_name")
    )

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Marks Entry"

    title_font = Font(bold=True, size=13, color="0F172A")
    meta_font = Font(size=10, color="334155")
    hdr_font = Font(bold=True, color="FFFFFF")
    hdr_fill = PatternFill(start_color="0E7490", end_color="0E7490", fill_type="solid")
    sub_fill = PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid")
    sub_font = Font(bold=True, size=9, color="0F172A")

    ws["A1"] = _safe_xl(f"{library.institute_name or library.library_name} ({library.library_code})")
    ws["A1"].font = title_font
    ws["A2"] = _safe_xl(f"Classroom: {classroom.name} ({classroom.class_code})")
    ws["A2"].font = meta_font
    ws["A3"] = _safe_xl(
        f"Session: {assessment.academic_session} | Assessment: {assessment.exam_name} "
        f"| Type: {assessment.result_type_label} [ASSESSMENT:{assessment.pk}|CLASSROOM:{classroom.pk}]"
    )
    ws["A3"].font = meta_font
    ws["A4"] = "Leave unassigned subject cells BLANK. Do NOT alter Student ID or headers."
    ws["A4"].font = Font(italic=True, size=9, color="475569")

    headers = ["Student ID", "Roll Number", "Student Full Name"]
    max_row = ["Max / Passing Marks", "—", "—"]
    for rs in res_subjects:
        headers.append(_safe_xl(f"{rs.classroom_subject.name} [SUB:{rs.pk}]"))
        max_row.append(f"Max: {rs.max_marks} | Pass: {rs.passing_marks}")

    ws.append(headers)  # Row 5
    ws.append(max_row)  # Row 6

    for col_idx in range(1, len(headers) + 1):
        c5 = ws.cell(row=5, column=col_idx)
        c5.font = hdr_font
        c5.fill = hdr_fill
        c5.alignment = Alignment(horizontal="center", vertical="center")
        c6 = ws.cell(row=6, column=col_idx)
        c6.font = sub_font
        c6.fill = sub_fill
        c6.alignment = Alignment(horizontal="center", vertical="center")

    for enr in enrollments:
        stu = enr.student
        row_vals = [
            _safe_xl(stu.member_id),
            _safe_xl(stu.roll_number or ""),
            _safe_xl(stu.full_name),
        ] + [None for _ in res_subjects]
        ws.append(row_vals)

    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 28
    for idx in range(4, len(headers) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 26

    ws.freeze_panes = "D7"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse_and_validate_result_excel(
    file_bytes: bytes,
    assessment: ClassroomResultAssessment,
    library,
    member=None,
    is_admin: bool = False,
) -> dict:
    """
    Validate uploaded marks Excel BEFORE saving anything to database.
    Returns:
      {
        "valid": bool,
        "errors": [{"row": int, "column": str, "student_id": str, "message": str}],
        "updates": [{"student_pk": int, "student_id": str, "student_name": str, "result_subject_pk": int,
                     "subject_name": str, "old_mark": str|None, "new_mark": str}],
        "summary": {"total_rows": int, "updates_count": int, "blank_cells": int, "error_count": int},
      }
    """
    classroom = assessment.classroom
    errors = []
    updates = []
    blank_cells = 0

    def _err(row_no, col_label, stu_id, msg):
        errors.append({
            "row": row_no,
            "column": col_label,
            "student_id": stu_id or "—",
            "message": msg,
        })

    if not file_bytes:
        _err(1, "File", "", "Uploaded Excel file is empty.")
        return {"valid": False, "errors": errors, "updates": [], "summary": {"total_rows": 0, "updates_count": 0, "blank_cells": 0, "error_count": len(errors)}}

    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    except Exception:
        _err(1, "File", "", "Invalid Excel format. Please upload a valid .xlsx workbook downloaded from the template.")
        return {"valid": False, "errors": errors, "updates": [], "summary": {"total_rows": 0, "updates_count": 0, "blank_cells": 0, "error_count": len(errors)}}

    ws = wb.active

    # 1. Verify Assessment & Classroom Metadata token in Rows 1-4
    meta_found = None
    for r_idx in range(1, 5):
        val = str(ws.cell(row=r_idx, column=1).value or "")
        m = _META_PATTERN.search(val)
        if m:
            meta_found = (int(m.group(1)), int(m.group(2)))
            break

    if meta_found is None:
        _err(3, "A", "", "Missing assessment/classroom template metadata. Download a fresh Excel template for this result.")
    else:
        meta_assess_id, meta_cls_id = meta_found
        if meta_cls_id != classroom.pk:
            _err(3, "A", "", f"Classroom mismatch: workbook belongs to Classroom ID {meta_cls_id}, not {classroom.name}.")
        if meta_assess_id != assessment.pk:
            _err(3, "A", "", f"Assessment mismatch: workbook belongs to Assessment ID {meta_assess_id}, not {assessment.exam_name}.")

    # 2. Verify Header Row (Row 5) & Subjects
    hdr_a = str(ws.cell(row=5, column=1).value or "").strip()
    hdr_c = str(ws.cell(row=5, column=3).value or "").strip()
    if hdr_a != "Student ID" or hdr_c != "Student Full Name":
        _err(5, "A–C", "", "Invalid header structure in Row 5. Expected 'Student ID', 'Roll Number', 'Student Full Name'.")

    res_subjects_by_pk = {
        rs.pk: rs
        for rs in assessment.subjects.select_related("classroom_subject")
    }
    subject_cols = []  # [(col_idx, col_letter, rs_obj_or_None, header_text)]
    max_col = ws.max_column or 0
    for c_idx in range(4, max_col + 1):
        raw_hdr = str(ws.cell(row=5, column=c_idx).value or "").strip()
        if not raw_hdr:
            continue
        col_let = get_column_letter(c_idx)
        sm = _SUB_COL_PATTERN.search(raw_hdr)
        if not sm:
            _err(5, col_let, "", f'Unrecognized subject column "{raw_hdr}". Do not modify template headers.')
            continue
        sub_pk = int(sm.group(1))
        rs = res_subjects_by_pk.get(sub_pk)
        if rs is None:
            _err(5, col_let, "", f'Subject ID {sub_pk} does not belong to this assessment.')
            continue
        subject_cols.append((c_idx, col_let, rs, raw_hdr))

    if not subject_cols:
        _err(5, "D", "", "No valid subject columns found in this Excel sheet.")

    # 3. Load enrolled students & existing marks
    enrolled_by_id = {
        enr.student.member_id.strip().upper(): enr.student
        for enr in ClassroomEnrollment.objects.filter(classroom=classroom).select_related("student")
    }
    existing_marks = {
        (m.result_subject_id, m.student_id): m.marks_obtained
        for m in ClassroomResultMark.objects.filter(assessment=assessment)
    }

    seen_student_ids = set()
    data_rows_count = 0

    for r_idx in range(7, (ws.max_row or 6) + 1):
        row_values = [ws.cell(row=r_idx, column=ci).value for ci in range(1, max(3, max_col) + 1)]
        if all(v is None or str(v).strip() == "" for v in row_values):
            continue

        data_rows_count += 1
        raw_sid = str(ws.cell(row=r_idx, column=1).value or "").strip()
        if raw_sid.startswith("'"):
            raw_sid = raw_sid[1:]
        norm_sid = "".join(raw_sid.split()).upper()

        if not norm_sid:
            _err(r_idx, "A", "", "Missing Student ID.")
            continue

        if norm_sid in seen_student_ids:
            _err(r_idx, "A", norm_sid, f'Duplicate Student ID "{norm_sid}" in Excel file.')
            continue
        seen_student_ids.add(norm_sid)

        student = enrolled_by_id.get(norm_sid)
        if student is None:
            _err(r_idx, "A", norm_sid, f'Student ID "{norm_sid}" is not enrolled in {classroom.name}.')
            continue

        for c_idx, col_let, rs, _hdr in subject_cols:
            cell_val = ws.cell(row=r_idx, column=c_idx).value
            if cell_val is None or str(cell_val).strip() == "":
                blank_cells += 1
                continue

            # Parse numeric mark strictly
            try:
                mark_dec = Decimal(str(cell_val).strip()).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                _err(
                    r_idx,
                    col_let,
                    norm_sid,
                    f'Invalid non-numeric mark "{cell_val}" in {rs.classroom_subject.name}.',
                )
                continue

            # Check authorization BEFORE/WITH range checks so unauthorized modification is caught clearly
            if not teacher_can_manage_subject(
                classroom, rs.classroom_subject, member=member, is_admin=is_admin
            ):
                _err(
                    r_idx,
                    col_let,
                    norm_sid,
                    f'Unauthorized subject entry: you are not assigned to enter/modify marks for "{rs.classroom_subject.name}".',
                )
                continue

            if mark_dec < Decimal("0.00"):
                _err(
                    r_idx,
                    col_let,
                    norm_sid,
                    f'Marks cannot be negative ({mark_dec}) in {rs.classroom_subject.name}.',
                )
                continue

            if mark_dec > rs.max_marks:
                _err(
                    r_idx,
                    col_let,
                    norm_sid,
                    f'Marks ({mark_dec}) exceed maximum marks ({rs.max_marks}) for {rs.classroom_subject.name}.',
                )
                continue

            old_val = existing_marks.get((rs.pk, student.pk))
            updates.append({
                "student_pk": student.pk,
                "student_id": student.member_id,
                "student_name": student.full_name,
                "result_subject_pk": rs.pk,
                "subject_name": rs.classroom_subject.name,
                "old_mark": str(old_val) if old_val is not None else None,
                "new_mark": str(mark_dec),
            })

    # 4. Check for missing enrolled students (only flag if classroom has enrolled students)
    for sid_upper, stu in enrolled_by_id.items():
        if sid_upper not in seen_student_ids:
            _err(
                7,
                "A",
                stu.member_id,
                f'Missing enrolled student "{stu.full_name} ({stu.member_id})" from Excel sheet.',
            )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "updates": updates,
        "summary": {
            "total_rows": data_rows_count,
            "updates_count": len(updates),
            "blank_cells": blank_cells,
            "error_count": len(errors),
        },
    }


def commit_validated_result_updates(
    assessment: ClassroomResultAssessment,
    updates: list[dict],
    member=None,
    is_admin: bool = False,
    actor_label: str = "",
) -> int:
    """
    Atomically persist validated Excel marks updates.
    Leaves any blank cells and unrelated teachers' subjects completely intact.
    """
    classroom = assessment.classroom
    rs_map = {
        rs.pk: rs
        for rs in assessment.subjects.select_related("classroom_subject")
    }
    enrolled_pks = set(
        ClassroomEnrollment.objects.filter(classroom=classroom).values_list("student_id", flat=True)
    )

    saved_count = 0
    with db_transaction.atomic():
        for row in updates:
            rs = rs_map.get(int(row["result_subject_pk"]))
            stu_pk = int(row["student_pk"])
            if rs is None or stu_pk not in enrolled_pks:
                raise ValueError("Invalid student or subject reference in upload preview.")
            if not teacher_can_manage_subject(
                classroom, rs.classroom_subject, member=member, is_admin=is_admin
            ):
                raise PermissionError(f'Unauthorized subject update for "{rs.classroom_subject.name}".')
            mark_val = Decimal(str(row["new_mark"])).quantize(Decimal("0.01"))
            if mark_val < Decimal("0.00") or mark_val > rs.max_marks:
                raise ValueError(f'Mark {mark_val} out of valid range 0..{rs.max_marks}.')

            ClassroomResultMark.objects.update_or_create(
                assessment=assessment,
                result_subject=rs,
                student_id=stu_pk,
                defaults={
                    "marks_obtained": mark_val,
                    "updated_by": member,
                    "updated_by_label": actor_label or (member.full_name if member else "Admin"),
                },
            )
            saved_count += 1

        action_type = (
            "correction"
            if assessment.status == ClassroomResultAssessment.STATUS_PUBLISHED
            else "excel_upload"
        )
        ClassroomResultAuditLog.objects.create(
            assessment=assessment,
            actor_member=member,
            actor_label=actor_label or (member.full_name if member else "Admin"),
            action=action_type,
            summary=f"Saved {saved_count} subject mark entries via validated Excel upload.",
            details_json={"saved_count": saved_count},
        )

    return saved_count


# ═════════════════════════════════════════════════════════════════════════════
# CLASSROOM ATTENDANCE MANAGEMENT SERVICES
# ═════════════════════════════════════════════════════════════════════════════

def default_academic_session(ref_date: Optional[date] = None) -> str:
    d = ref_date or date.today()
    return f"{d.year}–{d.year + 1}"


def parse_session_topics(raw_text: str = "", extra_list: Optional[list] = None) -> list[str]:
    """Parse one or multiple topic strings into a clean, deduplicated ordered list."""
    candidates = []
    if extra_list:
        candidates.extend(extra_list)
    if raw_text:
        candidates.extend(str(raw_text).replace("\n", ",").split(","))
    seen = set()
    out = []
    for item in candidates:
        clean = " ".join(str(item or "").split())
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
    return out


def register_classroom_topic(
    classroom: Classroom,
    raw_name: str,
    *,
    subject: Optional[ClassroomSubject] = None,
    created_by=None,
) -> tuple[ClassroomTopic, bool]:
    """
    Create or retrieve a canonical `ClassroomTopic` for `(classroom, subject)` using
    case/whitespace-normalized deduplication so minor casing or spacing differences
    never create duplicate topics.
    """
    clean = " ".join(str(raw_name or "").split())[:150]
    if len(clean) < 2:
        raise ValueError("Enter a valid topic name (at least 2 characters).")
    if subject is not None and subject.classroom_id != classroom.pk:
        raise ValueError("Selected subject does not belong to this classroom.")

    norm = clean.lower()
    qs = ClassroomTopic.objects.filter(classroom=classroom, normalized_name=norm)
    existing = qs.filter(subject=subject).first() if subject is not None else qs.filter(subject__isnull=True).first()
    if existing is not None:
        return existing, False

    obj = ClassroomTopic.objects.create(
        library=classroom.library,
        classroom=classroom,
        subject=subject,
        name=clean,
        normalized_name=norm,
        created_by=created_by,
    )
    return obj, True


def sync_classroom_topics_from_text(
    classroom: Classroom,
    raw_text: str = "",
    *,
    extra_list: Optional[list] = None,
    subject: Optional[ClassroomSubject] = None,
    created_by=None,
) -> list[str]:
    """Register/canonicalize all topics parsed from free text against `ClassroomTopic`."""
    parsed = parse_session_topics(raw_text, extra_list)
    canonical = []
    seen = set()
    for item in parsed:
        if len(item) >= 2:
            try:
                topic_obj, _ = register_classroom_topic(
                    classroom, item, subject=subject, created_by=created_by
                )
                resolved = topic_obj.name
            except Exception:
                resolved = item
        else:
            resolved = item
        if resolved.lower() not in seen:
            seen.add(resolved.lower())
            canonical.append(resolved)
    return canonical


def get_classroom_topics_for_actor(
    classroom: Classroom,
    *,
    allowed_subj_ids=None,
    is_full_manager: bool = True,
) -> list[dict]:
    """
    Return canonical reusable topics for this classroom (and backfill any legacy topics
    previously saved directly on Schedules or Attendance Sessions).
    """
    if not ClassroomTopic.objects.filter(classroom=classroom).exists():
        for sc in ClassroomSchedule.objects.filter(classroom=classroom).exclude(topic="").select_related("subject"):
            sync_classroom_topics_from_text(classroom, sc.topic, subject=sc.subject)
        for sess in ClassroomAttendanceSession.objects.filter(classroom=classroom).select_related("subject"):
            if sess.topics_json or sess.notes:
                sync_classroom_topics_from_text(
                    classroom, sess.notes, extra_list=list(sess.topics_json or []), subject=sess.subject
                )

    qs = (
        ClassroomTopic.objects.filter(classroom=classroom)
        .select_related("subject")
        .order_by("name", "pk")
    )
    if not is_full_manager and allowed_subj_ids is not None:
        qs = qs.filter(Q(subject__isnull=True) | Q(subject_id__in=allowed_subj_ids))

    return [
        {
            "id": t.pk,
            "name": t.name,
            "subject_id": t.subject_id,
            "subject_name": t.subject.name if t.subject else "",
        }
        for t in qs
    ]


def get_attendance_policy_thresholds(library, classroom: Optional[Classroom] = None) -> tuple[float, dict[int, float]]:
    """
    Resolve (overall_min_percentage, {subject_id: min_percentage}) from ClassroomAttendancePolicy.
    Defaults to 75.0% when no explicit institution/classroom policy is stored.
    """
    policies = list(
        ClassroomAttendancePolicy.objects.filter(library=library)
        .filter(Q(classroom__isnull=True) | Q(classroom=classroom))
    )
    inst_default = 75.0
    cls_default = None
    subj_map: dict[int, float] = {}
    for pol in policies:
        val = float(pol.minimum_percentage)
        if pol.classroom_id is None and pol.subject_id is None:
            inst_default = val
        elif classroom is not None and pol.classroom_id == classroom.pk:
            if pol.subject_id is None:
                cls_default = val
            else:
                subj_map[pol.subject_id] = val
    overall_min = cls_default if cls_default is not None else inst_default
    return overall_min, subj_map


def save_attendance_policy(
    *,
    library,
    minimum_percentage: Decimal,
    classroom: Optional[Classroom] = None,
    subject: Optional[ClassroomSubject] = None,
    updated_by=None,
) -> ClassroomAttendancePolicy:
    """Create or update an Institution, Classroom, or Subject minimum attendance percentage."""
    if minimum_percentage < Decimal("0") or minimum_percentage > Decimal("100"):
        raise ValueError("Minimum attendance percentage must be between 0 and 100.")
    if subject is not None and classroom is None:
        classroom = subject.classroom
    if classroom is not None and classroom.library_id != library.pk:
        raise ValueError("Selected classroom does not belong to this institution.")
    if subject is not None and subject.classroom_id != classroom.pk:
        raise ValueError("Selected subject does not belong to this classroom.")

    if classroom is None and subject is None:
        pol = ClassroomAttendancePolicy.objects.filter(
            library=library, classroom__isnull=True, subject__isnull=True
        ).first()
    elif subject is None:
        pol = ClassroomAttendancePolicy.objects.filter(
            library=library, classroom=classroom, subject__isnull=True
        ).first()
    else:
        pol = ClassroomAttendancePolicy.objects.filter(
            library=library, classroom=classroom, subject=subject
        ).first()

    if pol is None:
        pol = ClassroomAttendancePolicy(
            library=library,
            classroom=classroom,
            subject=subject,
            minimum_percentage=minimum_percentage,
            updated_by=updated_by,
        )
    else:
        pol.minimum_percentage = minimum_percentage
        pol.updated_by = updated_by
    pol.full_clean()
    pol.save()
    return pol


def compute_attendance_metrics(
    records,
    *,
    only_countable: bool = False,
    min_required: Optional[float] = None,
) -> dict:
    """
    Compute transparent attendance summary metrics over recorded attendance rows.

    - When `only_countable=True`, only sessions with `class_status == "conducted"` AND
      `attendance_status == "completed"` are included (excluding Cancelled, Not Conducted,
      Rescheduled, and Pending sessions).
    - Every Class Session has equal weight 1 regardless of scheduled/actual class duration.
    - When total_recorded == 0, attendance_percentage is None so views show 'No records'
      instead of dividing by zero or rendering a misleading percentage.
    """
    present = 0
    absent = 0

    for rec in records:
        if only_countable and not isinstance(rec, dict):
            sess = getattr(rec, "session", None)
            if sess is not None and not sess.is_countable:
                continue
        st = getattr(rec, "status", None) if not isinstance(rec, dict) else rec.get("status")
        if st == ClassroomAttendanceRecord.STATUS_PRESENT:
            present += 1
        elif st == ClassroomAttendanceRecord.STATUS_ABSENT:
            absent += 1

    total_recorded = present + absent
    pct = round((present / total_recorded) * 100.0, 1) if total_recorded > 0 else None
    req_met = (pct >= float(min_required)) if (pct is not None and min_required is not None) else None

    return {
        "total_recorded": total_recorded,
        "present": present,
        "absent": absent,
        "attended": present,
        "attendance_percentage": pct,
        "min_required_percentage": round(float(min_required), 1) if min_required is not None else None,
        "requirement_met": req_met,
    }


def compute_student_session_attendance(
    sessions,
    student_records,
    *,
    min_required: Optional[float] = None,
) -> dict:
    """
    Compute one student's attendance strictly from batch start across Conducted &
    Attendance Completed class sessions, regardless of student joining date:

      Attendance % = (Present Sessions / Total Conducted & Completed Sessions) * 100
    """
    countable_sessions = []
    seen_session_ids = set()
    for sess in sessions:
        if sess is None or not getattr(sess, "is_countable", False):
            continue
        if sess.pk not in seen_session_ids:
            seen_session_ids.add(sess.pk)
            countable_sessions.append(sess)

    status_by_session = {}
    for rec in student_records:
        sid = getattr(rec, "session_id", None)
        if sid in seen_session_ids:
            status_by_session[sid] = getattr(rec, "status", None)

    present_sessions = 0
    explicit_absent = 0
    for sess in countable_sessions:
        st = status_by_session.get(sess.pk)
        if st == ClassroomAttendanceRecord.STATUS_PRESENT:
            present_sessions += 1
        elif st == ClassroomAttendanceRecord.STATUS_ABSENT:
            explicit_absent += 1

    total_sessions = len(countable_sessions)
    absent_sessions = max(0, total_sessions - present_sessions)
    pct = round((present_sessions / total_sessions) * 100.0, 1) if total_sessions > 0 else None
    req_met = (pct >= float(min_required)) if (pct is not None and min_required is not None) else None

    return {
        "total_recorded": total_sessions,
        "total_sessions": total_sessions,
        "present": present_sessions,
        "present_sessions": present_sessions,
        "absent": absent_sessions,
        "absent_sessions": absent_sessions,
        "explicit_absent": explicit_absent,
        "attended": present_sessions,
        "attendance_percentage": pct,
        "min_required_percentage": round(float(min_required), 1) if min_required is not None else None,
        "requirement_met": req_met,
    }


def aggregate_session_metrics(
    metric_dicts,
    *,
    total_sessions: Optional[int] = None,
    min_required: Optional[float] = None,
) -> dict:
    """Aggregate multiple per-student session attendance metric dicts using Present Sessions / Total Sessions."""
    present = sum(int(m.get("present_sessions", m.get("present", 0)) or 0) for m in metric_dicts)
    absent = sum(int(m.get("absent_sessions", m.get("absent", 0)) or 0) for m in metric_dicts)
    total_recorded = present + absent
    pct = round((present / total_recorded) * 100.0, 1) if total_recorded > 0 else None
    req_met = (pct >= float(min_required)) if (pct is not None and min_required is not None) else None

    return {
        "total_recorded": total_recorded,
        "total_sessions": total_sessions if total_sessions is not None else total_recorded,
        "present": present,
        "present_sessions": present,
        "absent": absent,
        "absent_sessions": absent,
        "attended": present,
        "attendance_percentage": pct,
        "min_required_percentage": round(float(min_required), 1) if min_required is not None else None,
        "requirement_met": req_met,
    }


def find_matching_schedules_for_attendance(
    classroom: Classroom,
    attendance_date: date,
    *,
    subject: Optional[ClassroomSubject] = None,
    member=None,
    is_full_manager: bool = True,
) -> list[ClassroomSchedule]:
    """Return active (non-cancelled/rescheduled/not-conducted) schedules matching classroom, date, & optional subject."""
    qs = (
        ClassroomSchedule.objects.filter(
            classroom=classroom,
            library=classroom.library,
            class_date=attendance_date,
        )
        .exclude(
            status__in=[
                ClassroomSchedule.STATUS_CANCELLED,
                ClassroomSchedule.STATUS_NOT_CONDUCTED,
                ClassroomSchedule.STATUS_RESCHEDULED,
            ]
        )
        .select_related("subject", "teacher", "attendance_session")
        .order_by("start_time", "pk")
    )
    if subject is not None:
        qs = qs.filter(subject=subject)
    if not is_full_manager and member is not None:
        qs = qs.filter(Q(teacher=member) | Q(subject__teacher_assignments__teacher=member)).distinct()
    return list(qs)


def mark_schedule_status(schedule: ClassroomSchedule, *, new_status: str) -> ClassroomSchedule:
    """Update a schedule status and synchronize any linked attendance session so cancelled/not-conducted never count."""
    valid = {
        ClassroomSchedule.STATUS_UPCOMING,
        ClassroomSchedule.STATUS_COMPLETED,
        ClassroomSchedule.STATUS_CONDUCTED,
        ClassroomSchedule.STATUS_CANCELLED,
        ClassroomSchedule.STATUS_NOT_CONDUCTED,
        ClassroomSchedule.STATUS_RESCHEDULED,
    }
    if new_status not in valid:
        raise ValueError(f'Invalid schedule status "{new_status}".')
    with db_transaction.atomic():
        schedule.status = new_status
        schedule.save(update_fields=["status", "updated_at"])
        linked = schedule.linked_attendance_session
        if linked is not None:
            if new_status in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_NOT_CONDUCTED):
                linked.class_status = new_status
                linked.attendance_status = ClassroomAttendanceSession.ATTENDANCE_STATUS_NOT_APPLICABLE
                linked.save(update_fields=["class_status", "attendance_status", "updated_at"])
            elif new_status == ClassroomSchedule.STATUS_RESCHEDULED:
                linked.class_status = ClassroomAttendanceSession.CLASS_STATUS_RESCHEDULED
                linked.attendance_status = ClassroomAttendanceSession.ATTENDANCE_STATUS_PENDING
                linked.save(update_fields=["class_status", "attendance_status", "updated_at"])
            elif new_status == ClassroomSchedule.STATUS_UPCOMING:
                linked.class_status = ClassroomAttendanceSession.CLASS_STATUS_SCHEDULED
                linked.attendance_status = ClassroomAttendanceSession.ATTENDANCE_STATUS_PENDING
                linked.save(update_fields=["class_status", "attendance_status", "updated_at"])
    return schedule


def reschedule_classroom_schedule(
    old_schedule: ClassroomSchedule,
    *,
    new_date: date,
    new_start_time,
    new_end_time,
    new_topic: str = "",
) -> ClassroomSchedule:
    """
    Mark *old_schedule* as Rescheduled (excluded from attendance calculation) and create a
    new conflict-free ClassroomSchedule linked via `rescheduled_from`.
    """
    with db_transaction.atomic():
        mark_schedule_status(old_schedule, new_status=ClassroomSchedule.STATUS_RESCHEDULED)
        new_sched = ClassroomSchedule(
            library=old_schedule.library,
            classroom=old_schedule.classroom,
            subject=old_schedule.subject,
            subject_name=old_schedule.subject_name,
            teacher=old_schedule.teacher,
            class_mode=old_schedule.class_mode,
            class_date=new_date,
            start_time=new_start_time,
            end_time=new_end_time,
            topic=(new_topic or old_schedule.topic or "")[:250],
            batch_label=old_schedule.batch_label,
            instructions=old_schedule.instructions,
            status=ClassroomSchedule.STATUS_UPCOMING,
            rescheduled_from=old_schedule,
            location=old_schedule.location,
            building_name=old_schedule.building_name,
            room_number=old_schedule.room_number,
            floor=old_schedule.floor,
            meeting_platform=old_schedule.meeting_platform,
            meeting_title=old_schedule.meeting_title,
            meeting_link=old_schedule.meeting_link,
            meeting_id=old_schedule.meeting_id,
            meeting_passcode=old_schedule.meeting_passcode,
            created_by_admin=old_schedule.created_by_admin,
        )
        new_sched.full_clean()
        new_sched.save()
    return new_sched


def save_classroom_attendance_session(
    *,
    classroom: Classroom,
    library,
    attendance_date: date,
    subject: Optional[ClassroomSubject] = None,
    session_label: str = ClassroomAttendanceSession.DEFAULT_SESSION_LABEL,
    academic_session: str = "",
    notes: str = "",
    topics: Optional[list[str]] = None,
    batch_label: str = "",
    schedule: Optional[ClassroomSchedule] = None,
    source: Optional[str] = None,
    class_status: str = ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED,
    actual_start_time=None,
    actual_end_time=None,
    allow_extra_session: bool = False,
    taken_by=None,
    entries: dict[int, tuple[str, str]] | None = None,
    editing_session_id: Optional[int] = None,
    member=None,
    is_admin: bool = False,
) -> tuple[ClassroomAttendanceSession, bool, dict]:
    """
    Atomically create or update one attendance session, its student records, and audit history.
    Enforces classroom/subject authorization, student enrollment checks, tenant isolation,
    1:1 Scheduled Class linkage, duplicate prevention, and class_status eligibility rules.
    """
    if classroom.library_id != library.pk:
        raise PermissionError("Classroom does not belong to this institution.")

    is_full_manager, allowed_subj_ids, _ = get_actor_subject_scope(
        classroom, member=member, is_admin=is_admin
    )

    if schedule is not None:
        if schedule.classroom_id != classroom.pk or schedule.library_id != library.pk:
            raise ValueError("Selected scheduled class does not belong to this classroom.")
        if schedule.status in (
            ClassroomSchedule.STATUS_CANCELLED,
            ClassroomSchedule.STATUS_NOT_CONDUCTED,
            ClassroomSchedule.STATUS_RESCHEDULED,
        ):
            raise ValueError(
                f"Attendance cannot be marked for a {schedule.class_status_label} class."
            )
        if subject is None and schedule.subject is not None:
            subject = schedule.subject
        attendance_date = schedule.class_date
        if not batch_label:
            batch_label = schedule.display_batch
        if not notes and not topics and schedule.topic:
            notes = schedule.topic
        if not is_full_manager:
            if schedule.teacher_id != getattr(member, "pk", None) and not (
                schedule.subject and teacher_can_manage_subject(classroom, schedule.subject, member=member, is_admin=is_admin)
            ):
                raise PermissionError("You are not authorized to record attendance for this scheduled class.")

    if subject is not None:
        if subject.classroom_id != classroom.pk:
            raise ValueError("Selected subject does not belong to this classroom.")
        if not teacher_can_manage_subject(classroom, subject, member=member, is_admin=is_admin):
            raise PermissionError(f'You are not authorized to record attendance for "{subject.name}".')
    elif not is_full_manager:
        raise PermissionError("Please select one of your assigned subjects to record attendance.")

    if actual_start_time and actual_end_time and actual_end_time <= actual_start_time:
        raise ValueError("Actual end time must be after actual start time.")

    valid_class_statuses = {
        ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED,
        ClassroomAttendanceSession.CLASS_STATUS_CANCELLED,
        ClassroomAttendanceSession.CLASS_STATUS_NOT_CONDUCTED,
    }
    if class_status not in valid_class_statuses:
        class_status = ClassroomAttendanceSession.CLASS_STATUS_CONDUCTED

    is_not_conducted = class_status in (
        ClassroomAttendanceSession.CLASS_STATUS_CANCELLED,
        ClassroomAttendanceSession.CLASS_STATUS_NOT_CONDUCTED,
    )

    valid_statuses = {code for code, _ in ClassroomAttendanceRecord.STATUS_CHOICES}
    clean_entries = entries or {}
    if not is_not_conducted and not clean_entries:
        raise ValueError("Select attendance status for at least one enrolled student.")

    enrolled_students = {
        enr.student_id: enr.student
        for enr in ClassroomEnrollment.objects.filter(classroom=classroom)
        .select_related("student")
    }
    for stu_pk, (st_val, _rem) in clean_entries.items():
        if st_val not in valid_statuses:
            raise ValueError(f'Invalid attendance status "{st_val}".')
        stu = enrolled_students.get(int(stu_pk))
        if stu is None or stu.role != "student" or stu.owner_id != library.user_id:
            raise ValueError("Attendance can only be saved for students enrolled in this classroom.")

    # Auto-link / duplicate-check matching Scheduled Classes when editing_session_id is not given
    if schedule is None and editing_session_id is None and not allow_extra_session:
        candidates = find_matching_schedules_for_attendance(
            classroom,
            attendance_date,
            subject=subject,
            member=member,
            is_full_manager=is_full_manager,
        )
        if len(candidates) == 1:
            cand = candidates[0]
            existing_cand_sess = cand.linked_attendance_session
            if (
                existing_cand_sess is not None
                and existing_cand_sess.attendance_status == ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED
            ):
                raise ValueError(
                    f'Attendance is already completed for the scheduled class on {attendance_date} '
                    f'({cand.display_subject} · {cand.start_time.strftime("%H:%M")}–{cand.end_time.strftime("%H:%M")}). '
                    f'Open that existing session to edit attendance instead of creating a duplicate.'
                )
            # Only auto-link if the manual time wasn't explicitly set to a different slot
            if actual_start_time is None or actual_start_time == cand.start_time:
                schedule = cand
        elif len(candidates) > 1:
            # Check if actual_start_time uniquely identifies one candidate
            matched_by_time = [c for c in candidates if actual_start_time and c.start_time == actual_start_time]
            if len(matched_by_time) == 1:
                cand = matched_by_time[0]
                existing_cand_sess = cand.linked_attendance_session
                if (
                    existing_cand_sess is not None
                    and existing_cand_sess.attendance_status == ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED
                ):
                    raise ValueError(
                        f'Attendance is already completed for {cand.display_subject} '
                        f'({cand.start_time.strftime("%H:%M")}–{cand.end_time.strftime("%H:%M")}). '
                        f'Edit the existing record instead of creating a duplicate.'
                    )
                schedule = cand
            else:
                raise ValueError(
                    "Multiple scheduled classes exist for this subject on the selected date. "
                    "Please choose the exact scheduled class from the selector (or check Extra / Unscheduled Class)."
                )

    clean_label = " ".join((session_label or "").split()) or ClassroomAttendanceSession.DEFAULT_SESSION_LABEL
    if (
        schedule is None
        and editing_session_id is None
        and actual_start_time is not None
        and clean_label == ClassroomAttendanceSession.DEFAULT_SESSION_LABEL
    ):
        end_lbl = actual_end_time.strftime("%H:%M") if actual_end_time else ""
        clean_label = f"{actual_start_time.strftime('%H:%M')}–{end_lbl}" if end_lbl else actual_start_time.strftime("%H:%M")

    if schedule is not None and clean_label == ClassroomAttendanceSession.DEFAULT_SESSION_LABEL:
        clean_label = f"{schedule.start_time.strftime('%H:%M')}–{schedule.end_time.strftime('%H:%M')}"

    clean_acad = " ".join((academic_session or "").split()) or default_academic_session(attendance_date)
    topic_list = sync_classroom_topics_from_text(
        classroom, notes, extra_list=topics, subject=subject, created_by=taken_by or member
    )
    clean_notes = ", ".join(topic_list) if topic_list else " ".join((notes or "").split())
    clean_batch = " ".join((batch_label or (classroom.section if classroom else "")).split())[:60]

    resolved_source = source or (
        ClassroomAttendanceSession.SOURCE_SCHEDULED
        if schedule is not None
        else ClassroomAttendanceSession.SOURCE_MANUAL
    )
    resolved_att_status = (
        ClassroomAttendanceSession.ATTENDANCE_STATUS_NOT_APPLICABLE
        if is_not_conducted
        else ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED
    )
    sched_start = schedule.start_time if schedule is not None else None
    sched_end = schedule.end_time if schedule is not None else None
    actor_label = (taken_by.full_name if taken_by is not None else None) or (member.full_name if member is not None else "Institution Admin")

    with db_transaction.atomic():
        session = None
        created = False

        if editing_session_id:
            session = ClassroomAttendanceSession.objects.select_for_update().filter(
                pk=editing_session_id, classroom=classroom, library=library
            ).select_related("subject", "schedule").first()
            if session is None:
                raise ValueError("Selected attendance session was not found.")
            if not is_full_manager and session.subject_id not in allowed_subj_ids:
                raise PermissionError("You are not authorized to edit this attendance session.")

            if session.schedule_id is None:
                collision_qs = ClassroomAttendanceSession.objects.filter(
                    classroom=classroom,
                    attendance_date=attendance_date,
                    session_label__iexact=clean_label,
                    schedule__isnull=True,
                ).exclude(pk=session.pk)
                if subject is not None:
                    collision_qs = collision_qs.filter(subject=subject)
                else:
                    collision_qs = collision_qs.filter(subject__isnull=True)
                if collision_qs.exists():
                    raise ValueError(
                        f'An attendance register already exists for {attendance_date} '
                        f'({subject.name if subject else "General"} · {clean_label}). Open that session to update it.'
                    )
            if session.schedule_id is None:
                session.attendance_date = attendance_date
                session.subject = subject
                session.subject_name = subject.name if subject else (classroom.subject or "")
                session.session_label = clean_label
            session.academic_session = clean_acad
            session.batch_label = clean_batch
            session.class_status = class_status
            session.attendance_status = resolved_att_status
            session.topics_json = topic_list
            session.notes = clean_notes
            if actual_start_time is not None:
                session.actual_start_time = actual_start_time
            if actual_end_time is not None:
                session.actual_end_time = actual_end_time
            if taken_by is not None:
                session.taken_by = taken_by
            session.save()
        elif schedule is not None:
            existing_sched_sess = ClassroomAttendanceSession.objects.select_for_update().filter(
                schedule=schedule
            ).first()
            if existing_sched_sess is not None:
                if existing_sched_sess.attendance_status == ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED:
                    raise ValueError(
                        f'Attendance is already completed for this scheduled class ({schedule.display_subject} · '
                        f'{schedule.start_time.strftime("%H:%M")}–{schedule.end_time.strftime("%H:%M")}). '
                        f'Please edit the existing attendance record instead.'
                    )
                session = existing_sched_sess
                session.source = ClassroomAttendanceSession.SOURCE_SCHEDULED
                session.class_status = class_status
                session.attendance_status = resolved_att_status
                session.academic_session = clean_acad
                session.batch_label = clean_batch
                session.scheduled_start_time = sched_start
                session.scheduled_end_time = sched_end
                session.actual_start_time = actual_start_time or sched_start
                session.actual_end_time = actual_end_time or sched_end
                if topic_list:
                    session.topics_json = parse_session_topics(session.notes, list(session.topics_json or []) + topic_list)
                    session.notes = ", ".join(session.topics_json)
                if taken_by is not None:
                    session.taken_by = taken_by
                session.save()
            else:
                session = ClassroomAttendanceSession.objects.create(
                    library=library,
                    classroom=classroom,
                    schedule=schedule,
                    subject=subject,
                    subject_name=subject.name if subject else (classroom.subject or ""),
                    batch_label=clean_batch,
                    taken_by=taken_by,
                    academic_session=clean_acad,
                    attendance_date=attendance_date,
                    session_label=clean_label,
                    source=resolved_source,
                    class_status=class_status,
                    attendance_status=resolved_att_status,
                    topics_json=topic_list,
                    notes=clean_notes,
                    scheduled_start_time=sched_start,
                    scheduled_end_time=sched_end,
                    actual_start_time=actual_start_time or sched_start,
                    actual_end_time=actual_end_time or sched_end,
                )
                created = True
        else:
            existing_qs = ClassroomAttendanceSession.objects.select_for_update().filter(
                classroom=classroom,
                attendance_date=attendance_date,
                session_label__iexact=clean_label,
                schedule__isnull=True,
            )
            if subject is not None:
                existing_qs = existing_qs.filter(subject=subject)
            else:
                existing_qs = existing_qs.filter(subject__isnull=True)
            session = existing_qs.first()
            if session is None:
                if allow_extra_session:
                    # Pick unique label if needed
                    base_lbl = clean_label
                    idx_n = 2
                    while ClassroomAttendanceSession.objects.filter(
                        classroom=classroom,
                        attendance_date=attendance_date,
                        session_label__iexact=clean_label,
                        schedule__isnull=True,
                        **({"subject": subject} if subject is not None else {"subject__isnull": True}),
                    ).exists():
                        clean_label = f"{base_lbl} #{idx_n}"
                        idx_n += 1
                session = ClassroomAttendanceSession.objects.create(
                    library=library,
                    classroom=classroom,
                    subject=subject,
                    subject_name=subject.name if subject else (classroom.subject or ""),
                    batch_label=clean_batch,
                    taken_by=taken_by,
                    academic_session=clean_acad,
                    attendance_date=attendance_date,
                    session_label=clean_label,
                    source=resolved_source,
                    class_status=class_status,
                    attendance_status=resolved_att_status,
                    topics_json=topic_list,
                    notes=clean_notes,
                    actual_start_time=actual_start_time,
                    actual_end_time=actual_end_time,
                )
                created = True
            else:
                session.academic_session = clean_acad
                session.batch_label = clean_batch
                session.class_status = class_status
                session.attendance_status = resolved_att_status
                if topic_list:
                    merged_topics = parse_session_topics(session.notes, list(session.topics_json or []) + topic_list)
                    session.topics_json = merged_topics
                    session.notes = ", ".join(merged_topics)
                if actual_start_time is not None:
                    session.actual_start_time = actual_start_time
                if actual_end_time is not None:
                    session.actual_end_time = actual_end_time
                if taken_by is not None:
                    session.taken_by = taken_by
                session.save()

        # Sync linked ClassroomSchedule status cleanly
        linked_sched = schedule or session.schedule
        if linked_sched is not None:
            new_sched_status = (
                class_status
                if class_status in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_NOT_CONDUCTED)
                else ClassroomSchedule.STATUS_CONDUCTED
            )
            if linked_sched.status != new_sched_status or (clean_notes and not linked_sched.topic):
                linked_sched.status = new_sched_status
                if clean_notes and not linked_sched.topic:
                    linked_sched.topic = clean_notes[:250]
                linked_sched.save(update_fields=["status", "topic", "updated_at"])

        saved_records = []
        if not is_not_conducted:
            for stu_pk, (st_val, rem_val) in clean_entries.items():
                clean_rem = " ".join((rem_val or "").split())[:250]
                prev_rec = ClassroomAttendanceRecord.objects.filter(
                    session=session, student_id=int(stu_pk)
                ).first()
                old_st = prev_rec.status if prev_rec is not None else ""
                old_rem = prev_rec.remarks if prev_rec is not None else ""
                rec, rec_created = ClassroomAttendanceRecord.objects.update_or_create(
                    session=session,
                    student_id=int(stu_pk),
                    defaults={
                        "library": library,
                        "classroom": classroom,
                        "status": st_val,
                        "remarks": clean_rem,
                        "marked_by": taken_by,
                    },
                )
                saved_records.append(rec)
                if rec_created or old_st != st_val or old_rem != clean_rem:
                    ClassroomAttendanceHistory.objects.create(
                        library=library,
                        classroom=classroom,
                        session=session,
                        record=rec,
                        student_id=int(stu_pk),
                        action=(
                            ClassroomAttendanceHistory.ACTION_CREATED
                            if rec_created
                            else ClassroomAttendanceHistory.ACTION_UPDATED
                        ),
                        old_status=old_st,
                        new_status=st_val,
                        old_remarks=old_rem,
                        new_remarks=clean_rem,
                        changed_by=member,
                        changed_by_label=actor_label[:160],
                    )

    return session, created, compute_attendance_metrics(saved_records)


def get_teacher_attendance_context(
    classroom: Classroom,
    *,
    member=None,
    is_admin: bool = False,
    filter_date: str = "",
    filter_subject: str = "",
    filter_student: str = "",
    session_id: str = "",
    take_schedule_id: str = "",
    mark_date: str = "",
    mark_subject: str = "",
    mark_label: str = "",
) -> dict:
    """Build Teacher/Admin attendance marking grid, scheduled classes overview, history, policies & student summaries."""
    from django.utils import timezone as dj_timezone

    is_full_manager, allowed_subj_ids, allowed_subjects_qs = get_actor_subject_scope(
        classroom, member=member, is_admin=is_admin
    )
    today_local = dj_timezone.localdate()
    overall_min_pct, subj_min_map = get_attendance_policy_thresholds(classroom.library, classroom=classroom)

    # Scheduled classes for Teacher Attendance Dashboard & Take Attendance prefill
    all_sched_qs = (
        ClassroomSchedule.objects.filter(classroom=classroom, library=classroom.library)
        .select_related("subject", "teacher", "attendance_session")
        .order_by("class_date", "start_time", "pk")
    )
    if not is_full_manager:
        all_sched_qs = all_sched_qs.filter(
            Q(subject_id__in=allowed_subj_ids) | Q(teacher=member)
        ).distinct()
    all_schedules = list(all_sched_qs)

    today_schedules = [
        sc for sc in all_schedules
        if sc.class_date == today_local and sc.status not in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_RESCHEDULED)
    ]
    upcoming_schedules = [
        sc for sc in all_schedules
        if sc.class_date >= today_local and sc.status in (ClassroomSchedule.STATUS_UPCOMING, ClassroomSchedule.STATUS_ONGOING)
    ]
    pending_schedules = [
        sc for sc in all_schedules
        if sc.status not in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_NOT_CONDUCTED, ClassroomSchedule.STATUS_RESCHEDULED)
        and sc.attendance_status_code == ClassroomAttendanceSession.ATTENDANCE_STATUS_PENDING
    ]
    conducted_schedules = [
        sc for sc in all_schedules
        if sc.attendance_status_code == ClassroomAttendanceSession.ATTENDANCE_STATUS_COMPLETED
        or sc.status in (ClassroomSchedule.STATUS_CONDUCTED, ClassroomSchedule.STATUS_COMPLETED)
    ]

    take_schedule = None
    if str(take_schedule_id or "").strip().isdigit():
        take_schedule = all_sched_qs.filter(pk=int(str(take_schedule_id).strip())).first()

    sessions_qs = (
        ClassroomAttendanceSession.objects.filter(classroom=classroom, library=classroom.library)
        .select_related("subject", "taken_by", "schedule")
        .prefetch_related("records__student")
        .order_by("-attendance_date", "-updated_at", "-pk")
    )
    if not is_full_manager:
        sessions_qs = sessions_qs.filter(subject_id__in=allowed_subj_ids)

    selected_session = None
    if str(session_id or "").strip().isdigit():
        selected_session = sessions_qs.filter(pk=int(str(session_id).strip())).first()
    elif take_schedule is not None and take_schedule.linked_attendance_session is not None:
        selected_session = take_schedule.linked_attendance_session

    parsed_mark_date = today_local
    if selected_session is not None:
        parsed_mark_date = selected_session.attendance_date
    elif take_schedule is not None:
        parsed_mark_date = take_schedule.class_date
    elif mark_date:
        try:
            parsed_mark_date = date.fromisoformat(mark_date.strip())
        except ValueError:
            pass

    selected_mark_subj = None
    if selected_session is not None:
        selected_mark_subj = selected_session.subject
    elif take_schedule is not None:
        selected_mark_subj = take_schedule.subject
    elif str(mark_subject or "").strip().isdigit():
        selected_mark_subj = allowed_subjects_qs.filter(pk=int(str(mark_subject).strip())).first()
    elif not is_full_manager:
        selected_mark_subj = allowed_subjects_qs.order_by("name").first()

    if selected_session is not None:
        clean_mark_label = selected_session.session_label
    elif take_schedule is not None:
        clean_mark_label = f"{take_schedule.start_time.strftime('%H:%M')}–{take_schedule.end_time.strftime('%H:%M')}"
    else:
        clean_mark_label = " ".join((mark_label or "").split()) or ClassroomAttendanceSession.DEFAULT_SESSION_LABEL

    if selected_session is None and take_schedule is None and not str(take_schedule_id or "").strip():
        auto_qs = sessions_qs.filter(
            attendance_date=parsed_mark_date,
            session_label__iexact=clean_mark_label,
            schedule__isnull=True,
        )
        if selected_mark_subj is not None:
            auto_qs = auto_qs.filter(subject=selected_mark_subj)
        else:
            auto_qs = auto_qs.filter(subject__isnull=True)
        selected_session = auto_qs.first()

    existing_map = {}
    if selected_session is not None:
        existing_map = {r.student_id: r for r in selected_session.records.all()}

    enrollments = list(
        ClassroomEnrollment.objects.filter(classroom=classroom)
        .select_related("student", "student__department", "student__course")
        .order_by("student__roll_number", "student__first_name", "student__last_name", "student__member_id")
    )

    marking_rows = []
    for idx, enr in enumerate(enrollments, start=1):
        rec = existing_map.get(enr.student_id)
        marking_rows.append(
            {
                "serial_no": idx,
                "student": enr.student,
                "status": rec.status if rec is not None else "",
                "remarks": rec.remarks if rec is not None else "",
            }
        )

    # Apply history / report filters
    filtered_sessions_qs = sessions_qs
    parsed_filter_date = None
    if filter_date:
        try:
            parsed_filter_date = date.fromisoformat(filter_date.strip())
            filtered_sessions_qs = filtered_sessions_qs.filter(attendance_date=parsed_filter_date)
        except ValueError:
            parsed_filter_date = None

    clean_filter_subj = str(filter_subject or "").strip()
    if clean_filter_subj.isdigit():
        filtered_sessions_qs = filtered_sessions_qs.filter(subject_id=int(clean_filter_subj))
    else:
        clean_filter_subj = ""

    clean_filter_student = str(filter_student or "").strip()
    filtered_student_obj = None
    if clean_filter_student.isdigit():
        filtered_student_obj = next(
            (e.student for e in enrollments if e.student_id == int(clean_filter_student)),
            None,
        )
    if filtered_student_obj is None:
        clean_filter_student = ""

    filtered_sessions = list(filtered_sessions_qs)
    scope_countable_sessions = [sess for sess in filtered_sessions if sess.is_countable]
    raw_session_entries = []
    all_countable_records = []
    for sess in filtered_sessions:
        recs = sorted(
            sess.records.all(),
            key=lambda r: (
                (r.student.roll_number or "").lower(),
                (r.student.first_name or "").lower(),
                (r.student.last_name or "").lower(),
            ),
        )
        if sess.is_countable:
            all_countable_records.extend(recs)
        if filtered_student_obj is not None:
            recs = [r for r in recs if r.student_id == filtered_student_obj.pk]
            if not recs and sess.is_countable:
                continue
        metrics = compute_attendance_metrics(recs)
        raw_session_entries.append((sess, metrics, recs))

    records_by_student: dict[int, list[ClassroomAttendanceRecord]] = {}
    for rec in all_countable_records:
        records_by_student.setdefault(rec.student_id, []).append(rec)

    # Group all conducted & attendance-completed sessions by subject regardless of enrollment date
    subj_session_buckets: dict[str, dict] = {}
    for sess in scope_countable_sessions:
        s_id = sess.subject_id
        s_name = sess.display_subject
        key = f"sub:{s_id}" if s_id else f"name:{s_name.lower()}"
        if key not in subj_session_buckets:
            subj_session_buckets[key] = {
                "subject_id": s_id,
                "subject_name": s_name,
                "sessions": [],
            }
        subj_session_buckets[key]["sessions"].append(sess)
    sorted_subj_buckets = sorted(subj_session_buckets.values(), key=lambda x: x["subject_name"].lower())

    student_metrics_map: dict[int, dict] = {}
    student_summaries = []
    student_subject_report_rows = []
    subj_aggregate_metrics: dict[tuple[Optional[int], str], list[dict]] = {}
    for idx, enr in enumerate(enrollments, start=1):
        if filtered_student_obj is not None and enr.student_id != filtered_student_obj.pk:
            continue
        stu_recs = records_by_student.get(enr.student_id, [])
        stu_metrics = compute_student_session_attendance(
            scope_countable_sessions,
            stu_recs,
            min_required=overall_min_pct,
        )
        student_metrics_map[enr.student_id] = stu_metrics

        stu_subject_rows = []
        any_subject_below = False
        for b in sorted_subj_buckets:
            s_min = subj_min_map.get(b["subject_id"], overall_min_pct)
            sm = compute_student_session_attendance(
                b["sessions"],
                stu_recs,
                min_required=s_min,
            )
            if sm["requirement_met"] is False:
                any_subject_below = True
            stu_subject_rows.append({"subject_id": b["subject_id"], "subject_name": b["subject_name"], "metrics": sm})
            student_subject_report_rows.append({
                "student": enr.student,
                "subject_id": b["subject_id"],
                "subject_name": b["subject_name"],
                "metrics": sm,
            })
            subj_aggregate_metrics.setdefault((b["subject_id"], b["subject_name"]), []).append(sm)

        student_summaries.append(
            {
                "serial_no": idx,
                "student": enr.student,
                "metrics": stu_metrics,
                "subject_rows": stu_subject_rows,
                "any_subject_below": any_subject_below,
                "fully_eligible": bool(stu_metrics["requirement_met"] is True and not any_subject_below),
                "records": sorted(
                    stu_recs,
                    key=lambda r: (r.session.attendance_date, r.updated_at),
                    reverse=True,
                ),
            }
        )

    # Subject-wise report across conducted & completed sessions
    subject_reports = []
    for b in sorted_subj_buckets:
        s_min = subj_min_map.get(b["subject_id"], overall_min_pct)
        m_list = subj_aggregate_metrics.get((b["subject_id"], b["subject_name"]), [])
        subject_reports.append({
            "subject_id": b["subject_id"],
            "subject_name": b["subject_name"],
            "sessions_conducted": len(b["sessions"]),
            "metrics": aggregate_session_metrics(
                m_list,
                total_sessions=len(b["sessions"]),
                min_required=s_min,
            ),
        })

    session_rows = []
    for sess, metrics, recs in raw_session_entries:
        stu_rows = [
            {
                "record": r,
                "student": r.student,
                "student_metrics": student_metrics_map.get(r.student_id, {}),
            }
            for r in recs
        ]
        remark_entries = [
            {
                "student_name": r.student.full_name,
                "roll_number": r.student.roll_number,
                "status": r.status,
                "status_label": r.get_status_display(),
                "remarks": (r.remarks or "").strip(),
                "date": sess.attendance_date,
            }
            for r in sorted(
                recs,
                key=lambda rec: (
                    0 if rec.status == ClassroomAttendanceRecord.STATUS_ABSENT else 1,
                    (rec.student.roll_number or "").lower(),
                    (rec.student.first_name or "").lower(),
                ),
            )
            if (r.remarks or "").strip()
        ]
        session_rows.append(
            {
                "session": sess,
                "metrics": metrics,
                "student_records": stu_rows,
                "remark_entries": remark_entries,
            }
        )

    summary_totals = aggregate_session_metrics(
        [s["metrics"] for s in student_summaries],
        total_sessions=len(scope_countable_sessions),
        min_required=overall_min_pct,
    )
    summary_totals["total_students"] = len(enrollments)
    summary_totals["total_sessions"] = len(scope_countable_sessions)
    summary_totals["all_records_count"] = len(session_rows)
    filtered_student_metrics = (
        student_metrics_map.get(filtered_student_obj.pk) if filtered_student_obj is not None else None
    )
    filtered_student_remarks = []
    if filtered_student_obj is not None:
        filtered_student_remarks = [
            {
                "date": r.session.attendance_date,
                "subject": r.session.display_subject,
                "status": r.status,
                "status_label": r.get_status_display(),
                "remarks": (r.remarks or "").strip(),
            }
            for r in sorted(
                records_by_student.get(filtered_student_obj.pk, []),
                key=lambda rec: (rec.session.attendance_date, rec.updated_at),
                reverse=True,
            )
            if (r.remarks or "").strip()
        ]

    history_entries = list(
        ClassroomAttendanceHistory.objects.filter(classroom=classroom, library=classroom.library)
        .select_related("student", "session", "session__subject", "changed_by")
        .order_by("-changed_at", "-pk")[:35]
    )

    inactive_schedules = [
        sc for sc in all_schedules
        if sc.status in (
            ClassroomSchedule.STATUS_CANCELLED,
            ClassroomSchedule.STATUS_NOT_CONDUCTED,
            ClassroomSchedule.STATUS_RESCHEDULED,
        )
    ]
    classroom_policies = list(
        ClassroomAttendancePolicy.objects.filter(library=classroom.library)
        .filter(Q(classroom__isnull=True) | Q(classroom=classroom))
        .select_related("classroom", "subject")
        .order_by("classroom_id", "subject__name")
    )
    teacher_sub_buckets: dict[int, dict] = {}
    for sess, _m, _recs in raw_session_entries:
        if not sess.is_countable:
            continue
        tid = sess.taken_by_id or 0
        if tid not in teacher_sub_buckets:
            teacher_sub_buckets[tid] = {
                "teacher_name": sess.taken_by.full_name if sess.taken_by else "Institution Admin",
                "sessions_submitted": 0,
                "scheduled_count": 0,
                "manual_count": 0,
            }
        teacher_sub_buckets[tid]["sessions_submitted"] += 1
        if sess.source == ClassroomAttendanceSession.SOURCE_SCHEDULED:
            teacher_sub_buckets[tid]["scheduled_count"] += 1
        else:
            teacher_sub_buckets[tid]["manual_count"] += 1
    teacher_submission_rows = sorted(
        teacher_sub_buckets.values(), key=lambda x: x["sessions_submitted"], reverse=True
    )

    return {
        "selected_session": selected_session,
        "take_schedule": take_schedule,
        "filtered_student_metrics": filtered_student_metrics,
        "filtered_student_remarks": filtered_student_remarks,
        "mark_date": parsed_mark_date,
        "mark_subject_id": str(selected_mark_subj.pk) if selected_mark_subj else "",
        "mark_label": clean_mark_label,
        "mark_batch": (
            selected_session.display_batch
            if selected_session is not None
            else (take_schedule.display_batch if take_schedule is not None else (classroom.section or ""))
        ),
        "mark_notes": (
            selected_session.display_topics or selected_session.notes
            if selected_session is not None
            else (take_schedule.topic if take_schedule is not None else "")
        ),
        "mark_actual_start": (
            selected_session.actual_start_time
            if selected_session is not None
            else (take_schedule.start_time if take_schedule is not None else None)
        ),
        "mark_actual_end": (
            selected_session.actual_end_time
            if selected_session is not None
            else (take_schedule.end_time if take_schedule is not None else None)
        ),
        "marking_rows": marking_rows,
        "session_rows": session_rows,
        "student_summaries": student_summaries,
        "student_subject_report_rows": student_subject_report_rows,
        "subject_reports": subject_reports,
        "filtered_student": filtered_student_obj,
        "summary_totals": summary_totals,
        "today_schedules": today_schedules,
        "upcoming_schedules": upcoming_schedules,
        "pending_schedules": pending_schedules,
        "conducted_schedules": conducted_schedules,
        "inactive_schedules": inactive_schedules,
        "classroom_policies": classroom_policies,
        "teacher_submission_rows": teacher_submission_rows,
        "can_configure_policy": bool(is_full_manager or allowed_subj_ids),
        "recently_submitted_sessions": [r for r in session_rows if r["session"].is_countable][:6],
        "history_entries": history_entries,
        "policy_overall_min": round(overall_min_pct, 1),
        "policy_subject_map": subj_min_map,
        "filter_date": parsed_filter_date.isoformat() if parsed_filter_date else "",
        "filter_subject": clean_filter_subj,
        "filter_student": clean_filter_student,
        "status_choices": ClassroomAttendanceRecord.STATUS_CHOICES,
    }


def get_teacher_overall_attendance_details_context(
    classroom: Classroom,
    *,
    member,
) -> dict:
    """
    Build all three vertical sections for Teacher Portal's Overall Attendance Details Page
    by reusing `get_teacher_attendance_context` (zero duplicate calculation logic):
      1. Teacher-wise Class Attendance Report (logged-in teacher's own conducted & completed classes)
      2. Subject-wise Student Attendance Report
      3. Student Eligibility Report
    """
    att_ctx = get_teacher_attendance_context(classroom, member=member, is_admin=False)

    # Section 01: Strictly the logged-in teacher's Conducted & Attendance Completed sessions
    teacher_class_rows = []
    subj_taken_buckets: dict[str, dict] = {}
    total_present_all = 0
    total_possible_all = 0

    for srow in att_ctx["session_rows"]:
        sess = srow["session"]
        if not sess.is_countable:
            continue
        is_own_session = (
            sess.taken_by_id == getattr(member, "pk", None)
            or (
                sess.taken_by_id is None
                and sess.schedule is not None
                and sess.schedule.teacher_id == getattr(member, "pk", None)
            )
        )
        if not is_own_session:
            continue

        metrics = srow["metrics"]
        present_cnt = int(metrics.get("present", 0) or 0)
        absent_cnt = int(metrics.get("absent", 0) or 0)
        total_cnt = int(metrics.get("total_recorded", 0) or 0)
        total_present_all += present_cnt
        total_possible_all += total_cnt

        teacher_class_rows.append(
            {
                "session": sess,
                "subject_name": sess.display_subject,
                "topics": sess.display_topics or sess.notes or "",
                "total_students": total_cnt,
                "present_students": present_cnt,
                "absent_students": absent_cnt,
                "attendance_percentage": metrics.get("attendance_percentage"),
            }
        )

        s_id = sess.subject_id
        s_name = sess.display_subject
        s_key = f"sub:{s_id}" if s_id else f"name:{s_name.lower()}"
        if s_key not in subj_taken_buckets:
            subj_taken_buckets[s_key] = {
                "subject_id": s_id,
                "subject_name": s_name,
                "classes_taken": 0,
                "present_total": 0,
                "absent_total": 0,
                "possible_total": 0,
                "topics": [],
                "_seen_topics": set(),
            }
        subj_taken_buckets[s_key]["classes_taken"] += 1
        subj_taken_buckets[s_key]["present_total"] += present_cnt
        subj_taken_buckets[s_key]["absent_total"] += absent_cnt
        subj_taken_buckets[s_key]["possible_total"] += total_cnt
        for tp in parse_session_topics(sess.notes, list(sess.topics_json or [])):
            if tp.lower() not in subj_taken_buckets[s_key]["_seen_topics"]:
                subj_taken_buckets[s_key]["_seen_topics"].add(tp.lower())
                subj_taken_buckets[s_key]["topics"].append(tp)

    teacher_subject_breakdown = []
    for b in sorted(subj_taken_buckets.values(), key=lambda x: x["subject_name"].lower()):
        pos = b["possible_total"]
        b.pop("_seen_topics", None)
        b["topics_display"] = ", ".join(b["topics"])
        b["attendance_percentage"] = round((b["present_total"] / pos) * 100.0, 1) if pos > 0 else None
        teacher_subject_breakdown.append(b)

    teacher_overall_pct = (
        round((total_present_all / total_possible_all) * 100.0, 1)
        if total_possible_all > 0
        else None
    )

    # Section 03 eligibility counts from reused `student_summaries`
    student_summaries = att_ctx["student_summaries"]
    eligible_count = sum(
        1 for ss in student_summaries if ss["metrics"]["total_recorded"] > 0 and ss["fully_eligible"]
    )
    not_eligible_count = sum(
        1 for ss in student_summaries if ss["metrics"]["total_recorded"] > 0 and not ss["fully_eligible"]
    )
    no_records_count = sum(
        1 for ss in student_summaries if ss["metrics"]["total_recorded"] == 0
    )

    return {
        "att_ctx": att_ctx,
        "teacher_class_rows": teacher_class_rows,
        "teacher_total_classes": len(teacher_class_rows),
        "teacher_subject_breakdown": teacher_subject_breakdown,
        "teacher_total_present": total_present_all,
        "teacher_total_possible": total_possible_all,
        "teacher_overall_pct": teacher_overall_pct,
        "student_subject_report_rows": att_ctx["student_subject_report_rows"],
        "subject_reports": att_ctx["subject_reports"],
        "student_summaries": student_summaries,
        "policy_overall_min": att_ctx["policy_overall_min"],
        "eligible_count": eligible_count,
        "not_eligible_count": not_eligible_count,
        "no_records_count": no_records_count,
    }


def get_student_attendance_context(
    classroom: Classroom,
    student,
    *,
    filter_subject: str = "",
    filter_date: str = "",
) -> dict:
    """
    Build Student Portal 'My Attendance' context strictly isolated to `student`.
    Calculates Attendance Percentage from batch start across ALL sessions with
    `class_status == conducted` AND `attendance_status == completed`, regardless
    of the student's joining date: Present Sessions / Total Sessions * 100.
    """
    overall_min_pct, subj_min_map = get_attendance_policy_thresholds(classroom.library, classroom=classroom)
    all_classroom_sessions = list(
        ClassroomAttendanceSession.objects.filter(
            classroom=classroom,
            library=classroom.library,
        )
        .select_related("subject", "taken_by", "schedule")
        .order_by("-attendance_date", "-updated_at", "-pk")
    )
    countable_sessions = [s for s in all_classroom_sessions if s.is_countable]

    base_qs = (
        ClassroomAttendanceRecord.objects.filter(
            classroom=classroom,
            library=classroom.library,
            student=student,
        )
        .select_related("session", "session__subject", "session__taken_by", "session__schedule")
        .order_by("-session__attendance_date", "-session__updated_at", "-pk")
    )
    all_records = list(base_qs)
    countable_records = [r for r in all_records if r.session.is_countable]
    overall_metrics = compute_student_session_attendance(
        countable_sessions,
        countable_records,
        min_required=overall_min_pct,
    )

    latest_acad = ""
    if all_records:
        latest_acad = all_records[0].session.academic_session or ""
    elif all_classroom_sessions:
        latest_acad = all_classroom_sessions[0].academic_session or ""
    academic_session = latest_acad or default_academic_session()

    # Subject-wise breakdown across all conducted & completed sessions from batch start
    by_subject: dict[str, dict] = {}
    for sess in countable_sessions:
        subj_label = sess.display_subject
        subj_key = f"sub:{sess.subject_id}" if sess.subject_id else f"name:{subj_label.lower()}"
        if subj_key not in by_subject:
            by_subject[subj_key] = {
                "subject_id": sess.subject_id,
                "subject_name": subj_label,
                "sessions": [],
                "records": [],
            }
        by_subject[subj_key]["sessions"].append(sess)

    for rec in countable_records:
        subj_label = rec.session.display_subject
        subj_key = f"sub:{rec.session.subject_id}" if rec.session.subject_id else f"name:{subj_label.lower()}"
        if subj_key in by_subject:
            by_subject[subj_key]["records"].append(rec)

    subject_summaries = []
    any_subject_not_met = False
    for bucket in sorted(by_subject.values(), key=lambda b: b["subject_name"].lower()):
        s_min = subj_min_map.get(bucket["subject_id"], overall_min_pct)
        s_metrics = compute_student_session_attendance(
            bucket["sessions"],
            bucket["records"],
            min_required=s_min,
        )
        if s_metrics["requirement_met"] is False:
            any_subject_not_met = True
        remark_entries = [
            {
                "date": rec.session.attendance_date,
                "status": rec.status,
                "status_label": rec.get_status_display(),
                "remarks": (rec.remarks or "").strip(),
            }
            for rec in bucket["records"]
            if (rec.remarks or "").strip()
        ]
        subject_summaries.append(
            {
                "subject_id": bucket["subject_id"],
                "subject_name": bucket["subject_name"],
                "metrics": s_metrics,
                "remark_entries": remark_entries,
            }
        )

    # Daily attendance summary across all conducted & completed session dates
    daily_sessions: dict[date, list[ClassroomAttendanceSession]] = {}
    for sess in countable_sessions:
        daily_sessions.setdefault(sess.attendance_date, []).append(sess)
    daily_buckets: dict[date, list[ClassroomAttendanceRecord]] = {}
    for rec in countable_records:
        daily_buckets.setdefault(rec.session.attendance_date, []).append(rec)
    daily_summaries = []
    for d, d_sessions in sorted(daily_sessions.items(), key=lambda kv: kv[0], reverse=True):
        dm = compute_student_session_attendance(d_sessions, daily_buckets.get(d, []))
        dm["day_present"] = dm["present_sessions"] > 0
        daily_summaries.append({"date": d, "metrics": dm})

    # Filtered date-wise history for display
    clean_subj = str(filter_subject or "").strip()
    filtered_qs = base_qs
    filtered_countable_sessions = countable_sessions
    if clean_subj.isdigit():
        subj_pk = int(clean_subj)
        filtered_qs = filtered_qs.filter(session__subject_id=subj_pk)
        filtered_countable_sessions = [s for s in filtered_countable_sessions if s.subject_id == subj_pk]
    else:
        clean_subj = ""

    parsed_date = None
    if filter_date:
        try:
            parsed_date = date.fromisoformat(filter_date.strip())
            filtered_qs = filtered_qs.filter(session__attendance_date=parsed_date)
            filtered_countable_sessions = [s for s in filtered_countable_sessions if s.attendance_date == parsed_date]
        except ValueError:
            parsed_date = None

    filtered_records = list(filtered_qs)
    filtered_countable = [r for r in filtered_records if r.session.is_countable]

    return {
        "academic_session": academic_session,
        "overall": overall_metrics,
        "policy_overall_min": round(overall_min_pct, 1),
        "any_subject_not_met": any_subject_not_met,
        "overall_eligibility_met": bool(overall_metrics["requirement_met"] is True and not any_subject_not_met),
        "filtered_metrics": compute_student_session_attendance(filtered_countable_sessions, filtered_countable),
        "subject_summaries": subject_summaries,
        "daily_summaries": daily_summaries[:15],
        "records": filtered_records,
        "filter_subject": clean_subj,
        "filter_date": parsed_date.isoformat() if parsed_date else "",
    }


def get_teacher_attendance_overview_context(
    library,
    *,
    teacher=None,
    filter_classroom: str = "",
    filter_date: str = "",
) -> dict:
    """Build Teacher Portal Attendance Overview, Reports, Pending/Cancelled Schedules & Policy Controls."""
    from django.utils import timezone as dj_timezone

    if teacher is not None:
        classrooms = list(
            get_teacher_classrooms_queryset(library, teacher)
            .select_related("teacher")
            .prefetch_related("subjects")
            .order_by("name")
        )
    else:
        classrooms = list(
            Classroom.objects.filter(library=library)
            .select_related("teacher")
            .prefetch_related("subjects")
            .order_by("name")
        )

    full_manager_cls_ids = set()
    allowed_subjs_by_cls: dict[int, set[int]] = {}
    for cls in classrooms:
        if teacher is None:
            full_manager_cls_ids.add(cls.pk)
        else:
            is_full_m, subj_ids, _ = get_actor_subject_scope(cls, member=teacher, is_admin=False)
            if is_full_m:
                full_manager_cls_ids.add(cls.pk)
            else:
                allowed_subjs_by_cls[cls.pk] = set(subj_ids)

    overall_min_pct, _ = get_attendance_policy_thresholds(library, classroom=None)

    sessions_qs = (
        ClassroomAttendanceSession.objects.filter(library=library, classroom__in=classrooms)
        .select_related("classroom", "subject", "taken_by", "schedule")
        .prefetch_related("records__student")
        .order_by("-attendance_date", "-updated_at", "-pk")
    )
    sched_qs = (
        ClassroomSchedule.objects.filter(library=library, classroom__in=classrooms)
        .select_related("classroom", "subject", "teacher", "attendance_session")
        .order_by("-class_date", "start_time")
    )

    clean_cls = str(filter_classroom or "").strip()
    valid_cls_ids = {cls.pk for cls in classrooms}
    if clean_cls.isdigit() and int(clean_cls) in valid_cls_ids:
        sessions_qs = sessions_qs.filter(classroom_id=int(clean_cls))
        sched_qs = sched_qs.filter(classroom_id=int(clean_cls))
    else:
        clean_cls = ""

    parsed_date = None
    if filter_date:
        try:
            parsed_date = date.fromisoformat(filter_date.strip())
            sessions_qs = sessions_qs.filter(attendance_date=parsed_date)
            sched_qs = sched_qs.filter(class_date=parsed_date)
        except ValueError:
            parsed_date = None

    sessions = [
        s for s in sessions_qs
        if s.classroom_id in full_manager_cls_ids
        or (s.subject_id in allowed_subjs_by_cls.get(s.classroom_id, set()))
    ]
    schedules = [
        sc for sc in sched_qs
        if sc.classroom_id in full_manager_cls_ids
        or sc.teacher_id == getattr(teacher, "pk", None)
        or (sc.subject_id in allowed_subjs_by_cls.get(sc.classroom_id, set()))
    ]

    pending_schedules = [
        sc for sc in schedules
        if sc.status not in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_NOT_CONDUCTED, ClassroomSchedule.STATUS_RESCHEDULED)
        and sc.attendance_status_code == ClassroomAttendanceSession.ATTENDANCE_STATUS_PENDING
    ]
    inactive_schedules = [
        sc for sc in schedules
        if sc.status in (ClassroomSchedule.STATUS_CANCELLED, ClassroomSchedule.STATUS_NOT_CONDUCTED, ClassroomSchedule.STATUS_RESCHEDULED)
    ]

    # Classroom-wise summary (countable sessions from batch start regardless of joining date)
    cls_buckets: dict[int, dict] = {}
    target_classrooms = []
    for cls in classrooms:
        if clean_cls and str(cls.pk) != clean_cls:
            continue
        target_classrooms.append(cls)
        cls_min, _ = get_attendance_policy_thresholds(library, classroom=cls)
        cls_buckets[cls.pk] = {
            "classroom": cls,
            "sessions": 0,
            "pending": 0,
            "countable_sessions": [],
            "records": [],
            "min_pct": cls_min,
            "student_metrics": [],
        }
    for sc in pending_schedules:
        if sc.classroom_id in cls_buckets:
            cls_buckets[sc.classroom_id]["pending"] += 1

    # Enrolled students per target classroom
    cls_enrollments: dict[int, list] = {}
    for enr in (
        ClassroomEnrollment.objects.filter(classroom__in=target_classrooms)
        .select_related("student", "classroom")
        .order_by("student__first_name", "student__last_name", "student__member_id")
    ):
        cls_enrollments.setdefault(enr.classroom_id, []).append(enr)

    # Subject-wise, Teacher-wise, Student-wise aggregates
    subj_buckets: dict[str, dict] = {}
    teacher_buckets: dict[int, dict] = {}
    recs_by_cls_student: dict[tuple[int, int], list[ClassroomAttendanceRecord]] = {}

    for sess in sessions:
        if not sess.is_countable:
            continue
        recs = list(sess.records.all())
        if sess.classroom_id in cls_buckets:
            cls_buckets[sess.classroom_id]["sessions"] += 1
            cls_buckets[sess.classroom_id]["countable_sessions"].append(sess)
            cls_buckets[sess.classroom_id]["records"].extend(recs)

        s_key = f"{sess.classroom_id}:{sess.subject_id or sess.display_subject.lower()}"
        if s_key not in subj_buckets:
            subj_buckets[s_key] = {
                "classroom": sess.classroom,
                "subject": sess.subject,
                "subject_name": sess.display_subject,
                "sessions": 0,
                "countable_sessions": [],
                "records": [],
            }
        subj_buckets[s_key]["sessions"] += 1
        subj_buckets[s_key]["countable_sessions"].append(sess)
        subj_buckets[s_key]["records"].extend(recs)

        t_id = sess.taken_by_id or 0
        if t_id not in teacher_buckets:
            teacher_buckets[t_id] = {
                "teacher_name": sess.taken_by.full_name if sess.taken_by else "Institution Admin",
                "sessions_submitted": 0,
                "scheduled_count": 0,
                "manual_count": 0,
            }
        teacher_buckets[t_id]["sessions_submitted"] += 1
        if sess.source == ClassroomAttendanceSession.SOURCE_SCHEDULED:
            teacher_buckets[t_id]["scheduled_count"] += 1
        else:
            teacher_buckets[t_id]["manual_count"] += 1

        for r in recs:
            recs_by_cls_student.setdefault((sess.classroom_id, r.student_id), []).append(r)

    student_rows = []
    for cls in target_classrooms:
        cb = cls_buckets[cls.pk]
        cls_sessions = cb["countable_sessions"]
        for enr in cls_enrollments.get(cls.pk, []):
            stu_recs = recs_by_cls_student.get((cls.pk, enr.student_id), [])
            stu_m = compute_student_session_attendance(
                cls_sessions,
                stu_recs,
                min_required=cb["min_pct"],
            )
            cb["student_metrics"].append(stu_m)
            if cls_sessions or stu_recs:
                student_rows.append(
                    {
                        "student": enr.student,
                        "classroom": cls,
                        "metrics": stu_m,
                    }
                )
    student_rows.sort(key=lambda x: (x["student"].full_name.lower(), x["classroom"].name.lower()))

    classroom_rows = [
        {
            "classroom": b["classroom"],
            "sessions": b["sessions"],
            "pending": b["pending"],
            "metrics": aggregate_session_metrics(
                b["student_metrics"],
                total_sessions=b["sessions"],
                min_required=b["min_pct"],
            ),
        }
        for b in cls_buckets.values()
    ]
    subject_rows = []
    for b in sorted(subj_buckets.values(), key=lambda x: (x["classroom"].name.lower(), x["subject_name"].lower())):
        cls_pk = b["classroom"].pk
        sub_stu_metrics = [
            compute_student_session_attendance(
                b["countable_sessions"],
                recs_by_cls_student.get((cls_pk, enr.student_id), []),
                min_required=overall_min_pct,
            )
            for enr in cls_enrollments.get(cls_pk, [])
        ]
        subject_rows.append(
            {
                "classroom": b["classroom"],
                "subject_name": b["subject_name"],
                "sessions": b["sessions"],
                "metrics": aggregate_session_metrics(
                    sub_stu_metrics,
                    total_sessions=b["sessions"],
                    min_required=overall_min_pct,
                ),
            }
        )
    teacher_rows = sorted(teacher_buckets.values(), key=lambda x: x["sessions_submitted"], reverse=True)
    policies = list(
        ClassroomAttendancePolicy.objects.filter(library=library)
        .filter(Q(classroom__isnull=True) | Q(classroom__in=classrooms))
        .select_related("classroom", "subject", "updated_by")
        .order_by("classroom__name", "subject__name")
    )
    policy_subjects = [
        sub
        for cls in classrooms
        for sub in cls.subjects.all()
        if cls.pk in full_manager_cls_ids or sub.pk in allowed_subjs_by_cls.get(cls.pk, set())
    ]

    return {
        "today_local": dj_timezone.localdate(),
        "classrooms": classrooms,
        "manageable_classrooms": [cls for cls in classrooms if cls.pk in full_manager_cls_ids],
        "policy_subjects": policy_subjects,
        "can_set_default_policy": bool(teacher is None or full_manager_cls_ids),
        "overall_min_pct": round(overall_min_pct, 1),
        "overall_metrics": aggregate_session_metrics(
            [sr["metrics"] for sr in student_rows],
            min_required=overall_min_pct,
        ),
        "classroom_rows": classroom_rows,
        "subject_rows": subject_rows,
        "student_rows": student_rows,
        "teacher_rows": teacher_rows,
        "pending_schedules": pending_schedules,
        "inactive_schedules": inactive_schedules,
        "recent_sessions": sessions[:25],
        "policies": policies,
        "filter_classroom": clean_cls,
        "filter_date": parsed_date.isoformat() if parsed_date else "",
    }


def get_admin_attendance_dashboard_context(
    library,
    *,
    filter_classroom: str = "",
    filter_date: str = "",
) -> dict:
    return get_teacher_attendance_overview_context(
        library,
        teacher=None,
        filter_classroom=filter_classroom,
        filter_date=filter_date,
    )
