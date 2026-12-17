from __future__ import annotations

from io import BytesIO

import pandas as pd
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

from apps.academics.models import Assignment, Subject
from apps.academics.services import external_examiner_subject_ids, faculty_subject_ids
from apps.accounts.models import Student
from apps.core.rbac import permission_required
from apps.reports.pdf_service import generate_blank_master_pdf, generate_practical_list_pdf


def marks_queryset():
    return (
        Assignment.objects.select_related(
            "student",
            "student__user",
            "practical",
            "practical__subject",
            "submission",
            "submission__evaluation",
        )
        .filter(student__user__is_active=True)
        .order_by("student__enrollment_no", "practical__subject__code", "practical__practical_number")
    )


def marks_dataframe() -> pd.DataFrame:
    rows = []
    for a in marks_queryset():
        sub = getattr(a, "submission", None)
        ev = getattr(sub, "evaluation", None) if sub else None
        rows.append({
            "Enrollment": a.student.enrollment_no,
            "User ID": a.student.user_id,
            "Subject": a.practical.subject.code,
            "Practical": f"P{a.practical.practical_number}",
            "Status": a.status,
            "GitHub URL": sub.github_url if sub else "",
            "Marks": float(ev.total_marks) if ev else None,
            "Grade": ev.grade if ev else "",
        })
    return pd.DataFrame(rows, columns=["Enrollment", "User ID", "Subject", "Practical", "Status", "GitHub URL", "Marks", "Grade"])


@login_required
def download_master_pdf(request, subject_id: int):
    subject = get_object_or_404(Subject, id=subject_id)
    role_name = request.user.role.name if request.user.role else ""
    if role_name == "Faculty" and subject.id not in faculty_subject_ids(request.user):
        return HttpResponseForbidden("You do not have access to this subject.")
    if role_name == "External Examiner" and subject.id not in external_examiner_subject_ids(request.user)[0]:
        return HttpResponseForbidden("You do not have access to this subject.")
    if role_name not in ("Administrator", "Faculty", "External Examiner"):
        return HttpResponseForbidden("Access denied.")
    try:
        buf = generate_blank_master_pdf(subject.id)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Master_Practical_List_{subject.code}.pdf"'
    return resp


@login_required
def download_student_pdf(request, subject_id: int, student_id: int):
    subject = get_object_or_404(Subject, id=subject_id)
    student = get_object_or_404(Student.objects.select_related("user"), id=student_id)
    if not student.user.is_active:
        return HttpResponse("Student account is deactivated.", status=400)
    role_name = request.user.role.name if request.user.role else ""
    if role_name == "Student":
        if not hasattr(request.user, "student") or request.user.student.id != student.id:
            return HttpResponseForbidden("You can only download your own PDF.")
    elif role_name == "Faculty":
        if subject.id not in faculty_subject_ids(request.user):
            return HttpResponseForbidden("You do not have access to this subject.")
    elif role_name == "External Examiner":
        if subject.id not in external_examiner_subject_ids(request.user)[0]:
            return HttpResponseForbidden("You do not have access to this subject.")
    elif role_name != "Administrator":
        return HttpResponseForbidden("Access denied.")

    try:
        buf = generate_practical_list_pdf(subject_id=subject.id, student_id=student.id)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Practical_List_{subject.code}_{student.enrollment_no}.pdf"'
    return resp


@permission_required("admin.access")
def admin_export_csv(request):
    csv_bytes = marks_dataframe().to_csv(index=False).encode("utf-8")
    resp = HttpResponse(csv_bytes, content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="evaluation-report.csv"'
    return resp


@permission_required("admin.access")
def admin_export_xlsx(request):
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        marks_dataframe().to_excel(writer, index=False, sheet_name="Marks")
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="evaluation-report.xlsx"'
    return resp


@permission_required("admin.access")
def admin_export_pdf(request):
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4)
    frame = marks_dataframe().fillna("").astype(str)
    data = [list(frame.columns)] + frame.values.tolist() if not frame.empty else [list(frame.columns)]
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#14213d")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 7),
    ]))
    doc.build([table])
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = 'attachment; filename="evaluation-report.pdf"'
    return resp
