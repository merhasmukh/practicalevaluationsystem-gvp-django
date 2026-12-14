from __future__ import annotations

import re
from datetime import date

import pandas as pd
from django.contrib import messages
from django.db import IntegrityError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.academics.models import Assignment, Department, FacultySubject, Practical, Program, Subject
from apps.academics.services import (
    assign_faculty_subjects,
    assign_practical,
    build_bulk_import_template,
    build_practical_import_template,
    build_subject_import_template,
    bulk_assign_subjects_to_program,
    create_practical,
    create_program,
    delete_department,
    delete_practical,
    delete_program,
    delete_subject,
    delete_user,
    faculty_practicals,
    faculty_subject_ids,
    get_student_subject_progress,
    import_bulk_users_from_dataframe,
    import_practicals_from_dataframe,
    import_subjects_from_dataframe,
    subjects_for_faculty,
    update_practical,
    update_program,
    validate_bulk_user_import,
    validate_practical_import,
    validate_subject_import,
)
from apps.accounts.models import Permission, Role, RolePermission, Student, User
from apps.accounts.services import hash_password
from apps.core.models import audit
from apps.core.rbac import permission_required
from apps.evaluations.models import Evaluation, SubjectHeaderConfig, Submission
from apps.evaluations.services import (
    get_or_create_subject_header_config,
    submissions_for_faculty,
    update_subject_header_config,
)


def _parse_date(val: str | None) -> date | None:
    if not val:
        return None
    return date.fromisoformat(val.strip()[:10])


# ═════════════════════════════════════════════════════════════════════════════
# ADMINISTRATOR WORKSPACE
# ═════════════════════════════════════════════════════════════════════════════

@permission_required("admin.access")
def admin_workspace(request):
    tab = request.GET.get("tab", "master")
    sub = request.GET.get("sub", "programs")
    ctx: dict = {"tab": tab, "sub": sub}

    if tab == "master":
        if sub == "programs":
            ctx["programs"] = list(
                Program.objects.select_related("department")
                .annotate(subject_count=Count("subjects", distinct=True), student_count=Count("students", distinct=True))
                .order_by("code")
            )
            ctx["departments"] = list(Department.objects.order_by("code"))
            ctx["subjects"] = list(Subject.objects.select_related("program").order_by("code"))
        elif sub == "departments":
            ctx["departments"] = list(
                Department.objects.annotate(
                    program_count=Count("programs", distinct=True),
                    subject_count=Count("subjects", distinct=True),
                ).order_by("code")
            )
        else:
            ctx["subjects"] = list(Subject.objects.select_related("department", "program").order_by("code"))
            ctx["departments"] = list(Department.objects.order_by("code"))
            ctx["programs"] = list(Program.objects.order_by("code"))
            ctx["subject_preview"] = request.session.pop("subject_import_preview", None)

    elif tab == "faculty":
        faculty_users = list(
            User.objects.select_related("role")
            .prefetch_related("faculty_subjects__subject")
            .filter(role__name__in=["Faculty", "Administrator"])
            .order_by("full_name")
        )
        ctx["faculty_users"] = faculty_users
        ctx["all_subjects"] = list(Subject.objects.order_by("code"))
        ctx["non_faculty_users"] = list(
            User.objects.exclude(role__name="Faculty").order_by("full_name")
        )

    elif tab == "users":
        ctx["roles"] = list(Role.objects.order_by("name"))
        ctx["programs"] = list(Program.objects.order_by("code"))
        prog_filter_id = request.GET.get("program_id")
        students_qs = Student.objects.select_related("user", "program_ref").order_by("semester", "enrollment_no")
        if prog_filter_id:
            students_qs = students_qs.filter(program_ref_id=prog_filter_id)
        ctx["students"] = list(students_qs)
        ctx["selected_program_id"] = int(prog_filter_id) if prog_filter_id else None
        ctx["all_users"] = list(User.objects.select_related("role", "student", "student__program_ref").order_by("username"))

    elif tab == "import":
        ctx["import_type"] = request.GET.get("import_type", "student")
        ctx["user_import_preview"] = request.session.pop("user_import_preview", None)

    elif tab == "reports":
        from apps.reports.views import marks_queryset
        ctx["report_rows"] = list(marks_queryset()[:200])

    elif tab == "permissions":
        ctx["permissions"] = list(Permission.objects.order_by("code"))
        ctx["roles"] = list(Role.objects.prefetch_related("role_permissions__permission").order_by("name"))

    return render(request, "administration/workspace.html", ctx)


@permission_required("admin.access")
@require_POST
def admin_program_action(request):
    action = request.POST.get("action")
    try:
        if action == "create":
            create_program(
                code=request.POST.get("code", ""),
                name=request.POST.get("name", ""),
                duration_months=int(request.POST.get("duration_months") or 24),
                total_semesters=int(request.POST.get("total_semesters") or 4),
                department_id=int(request.POST.get("department_id")) if request.POST.get("department_id") else None,
                actor=request.user,
            )
            messages.success(request, "Programme added.")
        elif action == "update":
            update_program(
                program_id=int(request.POST["program_id"]),
                actor=request.user,
                code=request.POST.get("code", ""),
                name=request.POST.get("name", ""),
                duration_months=int(request.POST.get("duration_months") or 24),
                total_semesters=int(request.POST.get("total_semesters") or 4),
                department_id=int(request.POST.get("department_id")) if request.POST.get("department_id") else None,
            )
            messages.success(request, "Programme updated.")
        elif action == "delete":
            delete_program(int(request.POST["program_id"]), request.user)
            messages.success(request, "Programme deleted.")
    except (ValueError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=master&sub=programs")


@permission_required("admin.access")
@require_POST
def admin_department_action(request):
    action = request.POST.get("action")
    try:
        if action == "create":
            code = request.POST.get("code", "").strip().upper()
            name = request.POST.get("name", "").strip()
            if not code or not name:
                raise ValueError("Enter both a department code and name.")
            dept = Department.objects.create(code=code, name=name)
            audit(request.user, "CREATE_DEPARTMENT", "Department", dept.id, code)
            messages.success(request, "Department added.")
        elif action == "update":
            dept = get_object_or_404(Department, id=int(request.POST["department_id"]))
            dept.code = request.POST.get("code", "").strip().upper() or dept.code
            dept.name = request.POST.get("name", "").strip() or dept.name
            dept.save()
            audit(request.user, "UPDATE_DEPARTMENT", "Department", dept.id, dept.code)
            messages.success(request, "Department updated.")
        elif action == "delete":
            delete_department(int(request.POST["department_id"]), request.user)
            messages.success(request, "Department deleted.")
    except (ValueError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=master&sub=departments")


@permission_required("admin.access")
@require_POST
def admin_subject_action(request):
    action = request.POST.get("action")
    try:
        if action == "create":
            code = request.POST.get("code", "").strip().upper()
            name = request.POST.get("name", "").strip()
            if not code or not name:
                raise ValueError("Enter a subject code and name.")
            subj = Subject.objects.create(
                code=code,
                name=name,
                semester=int(request.POST.get("semester") or 1),
                department_id=int(request.POST["department_id"]),
                program_id=int(request.POST["program_id"]) if request.POST.get("program_id") else None,
            )
            audit(request.user, "CREATE_SUBJECT", "Subject", subj.id, subj.code)
            messages.success(request, f"Subject {subj.code} added.")
        elif action == "update":
            subj = get_object_or_404(Subject, id=int(request.POST["subject_id"]))
            subj.code = request.POST.get("code", "").strip().upper() or subj.code
            subj.name = request.POST.get("name", "").strip() or subj.name
            subj.semester = int(request.POST.get("semester") or subj.semester)
            subj.department_id = int(request.POST["department_id"])
            subj.program_id = int(request.POST["program_id"]) if request.POST.get("program_id") else None
            subj.save()
            audit(request.user, "UPDATE_SUBJECT", "Subject", subj.id, subj.code)
            messages.success(request, "Subject updated.")
        elif action == "delete":
            delete_subject(int(request.POST["subject_id"]), request.user)
            messages.success(request, "Subject deleted.")
        elif action == "bulk_assign_program":
            subject_ids = [int(x) for x in request.POST.getlist("subject_ids")]
            prog_id = int(request.POST["program_id"])
            sem = int(request.POST.get("semester") or 0) or None
            if not subject_ids:
                raise ValueError("Select at least one subject.")
            count = bulk_assign_subjects_to_program(subject_ids, prog_id, sem, request.user)
            messages.success(request, f"Linked {count} subject(s) to programme.")
        elif action == "bulk_import":
            uploaded = request.FILES.get("excel_file")
            if not uploaded:
                raise ValueError("Choose an Excel file to import.")
            df = pd.read_excel(uploaded)
            summary = import_subjects_from_dataframe(df, request.user)
            messages.success(
                request,
                f"Imported {summary['imported']} subject(s); skipped {summary['skipped']}; failed {summary['failed']}.",
            )
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=master&sub=subjects")


@permission_required("admin.access")
def download_subject_template(request):
    data = build_subject_import_template()
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="subject_template.xlsx"'
    return resp


@permission_required("admin.access")
@require_POST
def admin_faculty_action(request):
    action = request.POST.get("action")
    try:
        if action == "create":
            mode = request.POST.get("mode", "new")
            subject_ids = [int(x) for x in request.POST.getlist("subject_ids")]
            faculty_role, _ = Role.objects.get_or_create(name="Faculty")
            if mode == "new":
                username = request.POST.get("username", "").strip()
                full_name = request.POST.get("full_name", "").strip()
                email = request.POST.get("email", "").strip().lower()
                password = request.POST.get("password", "")
                if not all([username, full_name, email, password]):
                    raise ValueError("Complete username, full name, email, and password.")
                target = User.objects.create(
                    username=username,
                    full_name=full_name,
                    email=email,
                    password=hash_password(password),
                    role=faculty_role,
                    is_active=True,
                )
                assign_faculty_subjects(target, subject_ids, request.user)
                audit(request.user, "CREATE_FACULTY", "User", target.id, target.username)
                messages.success(request, "Faculty account created.")
            else:
                target = get_object_or_404(User, id=int(request.POST["existing_user_id"]))
                target.role = faculty_role
                target.save(update_fields=["role"])
                assign_faculty_subjects(target, subject_ids, request.user)
                audit(request.user, "PROMOTE_FACULTY", "User", target.id, target.username)
                messages.success(request, "User promoted to faculty.")
        elif action == "update":
            member = get_object_or_404(User, id=int(request.POST["faculty_id"]))
            member.full_name = request.POST.get("full_name", "").strip() or member.full_name
            member.email = request.POST.get("email", "").strip().lower() or member.email
            member.is_active = request.POST.get("is_active") == "on"
            new_pw = request.POST.get("new_password", "")
            if new_pw:
                member.password = hash_password(new_pw)
            member.save()
            subject_ids = [int(x) for x in request.POST.getlist("subject_ids")]
            assign_faculty_subjects(member, subject_ids, request.user)
            audit(request.user, "UPDATE_FACULTY", "User", member.id, member.username)
            messages.success(request, f"Updated {member.full_name}.")
        elif action == "delete":
            delete_user(int(request.POST["faculty_id"]), request.user)
            messages.success(request, "Faculty account deleted.")
    except (ValueError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=faculty")


@permission_required("admin.access")
@require_POST
def admin_user_action(request):
    action = request.POST.get("action")
    try:
        if action == "create":
            role = get_object_or_404(Role, id=int(request.POST["role_id"]))
            username = request.POST.get("username", "").strip()
            full_name = request.POST.get("full_name", "").strip()
            email = request.POST.get("email", "").strip().lower()
            password = request.POST.get("password", "")
            if not all([username, full_name, email, password]):
                raise ValueError("Complete all required fields.")
            is_student = role.name == "Student"
            if is_student:
                prog_id = int(request.POST.get("program_id") or 0)
                prog = Program.objects.filter(id=prog_id).first()
                if not prog:
                    raise ValueError("Select a Programme for the student profile.")
                if not re.match(r"^(\d{9}|\d{12})$", username):
                    raise ValueError("Student Enrollment No. must be 9 or 12 digits.")
                if not re.match(r"^(\d{9}|\d{12})\.gvp@gujaratvidyapith\.org$", email, re.IGNORECASE):
                    raise ValueError("Student email must match '<enrollment>.gvp@gujaratvidyapith.org'.")
                if email.split(".gvp@")[0].lower() != username.lower():
                    raise ValueError("Email enrollment number does not match Enrollment No.")
            user = User.objects.create(
                username=username,
                full_name=full_name,
                email=email,
                password=hash_password(password),
                role=role,
                is_active=True,
                is_staff=(role.name == "Administrator"),
            )
            if is_student:
                prog = Program.objects.get(id=int(request.POST["program_id"]))
                Student.objects.create(
                    user=user,
                    enrollment_no=username,
                    semester=int(request.POST.get("semester") or 1),
                    program=prog.code,
                    program_ref=prog,
                )
            audit(request.user, "CREATE_USER", "User", user.id, user.username)
            messages.success(request, "User account created.")
        elif action == "update":
            target = get_object_or_404(User, id=int(request.POST["user_id"]))
            role = get_object_or_404(Role, id=int(request.POST["role_id"]))
            target.full_name = request.POST.get("full_name", "").strip() or target.full_name
            target.email = request.POST.get("email", "").strip().lower() or target.email
            target.is_active = request.POST.get("is_active") == "on"
            target.role = role
            target.is_staff = (role.name == "Administrator")
            new_pw = request.POST.get("new_password", "")
            if new_pw:
                target.password = hash_password(new_pw)
            target.save()
            if hasattr(target, "student"):
                enr = request.POST.get("enrollment_no", "").strip()
                if not enr:
                    raise ValueError("Enrollment number cannot be empty.")
                target.student.enrollment_no = enr
                if request.POST.get("program_id"):
                    prog = get_object_or_404(Program, id=int(request.POST["program_id"]))
                    target.student.program_ref = prog
                    target.student.program = prog.code
                target.student.semester = int(request.POST.get("semester") or target.student.semester)
                target.student.save()
            audit(request.user, "UPDATE_USER", "User", target.id, target.username)
            messages.success(request, "User updated.")
        elif action == "delete":
            delete_user(int(request.POST["user_id"]), request.user)
            messages.success(request, "User deleted.")
    except (ValueError, IntegrityError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=users")


@permission_required("admin.access")
@require_POST
def admin_bulk_user_import(request):
    import_type = request.POST.get("import_type", "student")
    uploaded = request.FILES.get("excel_file")
    if not uploaded:
        messages.error(request, "Choose an Excel file to import.")
        return redirect(f"{reverse('academics:admin_workspace')}?tab=import&import_type={import_type}")
    try:
        df = pd.read_excel(uploaded)
        summary = import_bulk_users_from_dataframe(df, import_type, request.user)
        messages.success(
            request,
            f"Imported {summary['imported']} {import_type}(s); skipped {summary['skipped']}; failed {summary['failed']}.",
        )
    except Exception as exc:
        messages.error(request, f"Import failed: {exc}")
    return redirect(f"{reverse('academics:admin_workspace')}?tab=import&import_type={import_type}")


@permission_required("admin.access")
def download_user_template(request, user_type: str):
    try:
        data = build_bulk_import_template(user_type)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{user_type}_import_template.xlsx"'
    return resp


@permission_required("admin.access")
@require_POST
def admin_permission_action(request):
    action = request.POST.get("action")
    try:
        if action == "create_permission":
            code = request.POST.get("code", "").strip()
            desc = request.POST.get("description", "").strip()
            if not code:
                raise ValueError("Enter a permission code.")
            perm, _ = Permission.objects.get_or_create(code=code, defaults={"description": desc})
            audit(request.user, "CREATE_PERMISSION", "Permission", perm.id, perm.code)
            messages.success(request, "Permission created.")
        elif action == "grant_permission":
            perm = get_object_or_404(Permission, id=int(request.POST["permission_id"]))
            role_ids = [int(r) for r in request.POST.getlist("role_ids")]
            for rid in role_ids:
                RolePermission.objects.get_or_create(role_id=rid, permission=perm)
            audit(request.user, "GRANT_PERMISSION", "Permission", perm.id, f"roles={role_ids}")
            messages.success(request, "Permission granted to selected roles.")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:admin_workspace')}?tab=permissions")


# ═════════════════════════════════════════════════════════════════════════════
# FACULTY WORKSPACE
# ═════════════════════════════════════════════════════════════════════════════

@permission_required("faculty.access")
def faculty_workspace(request):
    subjects = subjects_for_faculty(request.user)
    if not subjects:
        return render(request, "faculty/workspace.html", {"subjects": [], "tab": "create"})

    tab = request.GET.get("tab", "create")
    subj_ids = [s.id for s in subjects]

    prac_count = Practical.objects.filter(subject_id__in=subj_ids).count()
    sub_qs = Submission.objects.filter(
        assignment__practical__subject_id__in=subj_ids,
        assignment__status__in=["Submitted", "Late"],
    )
    sub_count = sub_qs.count()
    pending_eval_count = sub_qs.filter(evaluation__isnull=True).count()

    ctx: dict = {
        "subjects": subjects,
        "tab": tab,
        "prac_count": prac_count,
        "sub_count": sub_count,
        "pending_eval_count": pending_eval_count,
    }

    if tab == "create":
        manage_subj_id = request.GET.get("manage_subject_id")
        manage_subject = next((s for s in subjects if str(s.id) == str(manage_subj_id)), subjects[0])
        subject_practicals = faculty_practicals(request.user, subject_id=manage_subject.id)
        sel_prac_id = request.GET.get("practical_id")
        selected_practical = (
            next((p for p in subject_practicals if str(p.id) == str(sel_prac_id)), subject_practicals[0])
            if subject_practicals
            else None
        )
        ctx.update({
            "manage_subject": manage_subject,
            "subject_practicals": subject_practicals,
            "selected_practical": selected_practical,
        })

    elif tab == "assign":
        assign_subj_id = request.GET.get("subject_id")
        chosen_subject = next((s for s in subjects if str(s.id) == str(assign_subj_id)), subjects[0])
        practicals = list(Practical.objects.filter(subject=chosen_subject).order_by("practical_number"))
        sel_prac_id = request.GET.get("practical_id")
        selected_practical = (
            next((p for p in practicals if str(p.id) == str(sel_prac_id)), practicals[0])
            if practicals
            else None
        )
        prog_code = chosen_subject.program.code if chosen_subject.program else "MCA"
        prog_id = chosen_subject.program_id
        sem_val = chosen_subject.semester or 1
        cohort_students = list(
            Student.objects.select_related("user")
            .filter(
                Q(program_ref_id=prog_id) | (Q(program_ref__isnull=True) & Q(program=prog_code)),
                semester=sem_val,
            )
            .order_by("enrollment_no")
        )
        assigned_map: dict[int, Assignment] = {}
        if selected_practical:
            assigned_map = {
                a.student_id: a
                for a in Assignment.objects.select_related("student__user").filter(practical=selected_practical)
            }
        unassigned = [s for s in cohort_students if s.id not in assigned_map]
        already_assigned = [assigned_map[s.id] for s in cohort_students if s.id in assigned_map]
        ctx.update({
            "chosen_subject": chosen_subject,
            "practicals": practicals,
            "selected_practical": selected_practical,
            "prog_code": prog_code,
            "sem_val": sem_val,
            "cohort_students": cohort_students,
            "unassigned": unassigned,
            "already_assigned": already_assigned,
        })

    elif tab == "evaluate":
        eval_subj_id = request.GET.get("subject_id")
        subj_filter = int(eval_subj_id) if eval_subj_id else None
        submissions = submissions_for_faculty(request.user, subject_id=subj_filter)
        sel_sub_id = request.GET.get("submission_id")
        selected_submission = (
            next((s for s in submissions if str(s.id) == str(sel_sub_id)), submissions[0])
            if submissions
            else None
        )
        ctx.update({
            "subj_filter": subj_filter,
            "submissions": submissions,
            "selected_submission": selected_submission,
            "available_grades": (
                ["B", "C", "D", "E", "F"]
                if (selected_submission and selected_submission.is_late)
                else ["A", "B", "C", "D", "E", "F"]
            ),
        })

    elif tab == "pdf":
        pdf_subj_id = request.GET.get("subject_id")
        selected_subj = next((s for s in subjects if str(s.id) == str(pdf_subj_id)), subjects[0])
        header_cfg = get_or_create_subject_header_config(selected_subj.id, faculty_user=request.user)
        has_practicals = Practical.objects.filter(subject=selected_subj).exists()
        ctx.update({
            "selected_subj": selected_subj,
            "header_cfg": header_cfg,
            "has_practicals": has_practicals,
        })

    elif tab == "reports":
        rpt_subj_id = request.GET.get("subject_id")
        rpt_subj = next((s for s in subjects if str(s.id) == str(rpt_subj_id)), subjects[0])
        progress_rows = get_student_subject_progress(rpt_subj.id)
        drill_sid = request.GET.get("student_id")
        if not drill_sid and progress_rows:
            drill_sid = progress_rows[0]["student_id"]
        drill_assignments = []
        if drill_sid:
            drill_assignments = list(
                Assignment.objects.select_related("practical", "submission", "submission__evaluation")
                .filter(student_id=drill_sid, practical__subject_id=rpt_subj.id)
                .order_by("practical__practical_number")
            )
        ctx.update({
            "rpt_subj": rpt_subj,
            "progress_rows": progress_rows,
            "total_students": len(progress_rows),
            "total_prac": progress_rows[0]["total"] if progress_rows else 0,
            "fully_submitted": sum(1 for r in progress_rows if r["submitted"] == r["total"]),
            "fully_graded": sum(1 for r in progress_rows if r["graded"] == r["total"]),
            "drill_sid": int(drill_sid) if drill_sid else None,
            "drill_assignments": drill_assignments,
        })

    return render(request, "faculty/workspace.html", ctx)


@permission_required("faculty.access")
@require_POST
def faculty_create_practical(request):
    subj_id = int(request.POST["subject_id"])
    if subj_id not in faculty_subject_ids(request.user):
        messages.error(request, "You are not assigned to this subject.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")
    try:
        sub_date = _parse_date(request.POST.get("submission_date"))
        asgn_date = _parse_date(request.POST.get("assigned_date"))
        p = create_practical(
            subject_id=subj_id,
            title=request.POST.get("title", ""),
            description=request.POST.get("description", ""),
            learning_outcome=request.POST.get("learning_outcome", ""),
            difficulty=request.POST.get("difficulty", "Medium"),
            grade="A",
            submission_date=sub_date,
            creator=request.user,
            unit_name=request.POST.get("unit_name"),
            practical_code=request.POST.get("practical_code"),
            assigned_date=asgn_date,
        )
        messages.success(request, f"Practical P{p.practical_number} created for {p.subject.code}.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create&manage_subject_id={subj_id}&practical_id={p.id}")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")


@permission_required("faculty.access")
@require_POST
def faculty_update_practical(request, practical_id: int):
    practical = get_object_or_404(Practical, id=practical_id)
    if practical.subject_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this practical.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")
    try:
        update_practical(
            practical_id=practical.id,
            actor=request.user,
            practical_number=int(request.POST.get("practical_number") or practical.practical_number),
            title=request.POST.get("title", ""),
            description=request.POST.get("description", ""),
            learning_outcome=request.POST.get("learning_outcome", ""),
            difficulty=request.POST.get("difficulty", "Medium"),
            max_marks=int(request.POST.get("max_marks") or practical.max_marks),
            submission_date=_parse_date(request.POST.get("submission_date")),
            submission_days=int(request.POST.get("submission_days") or practical.submission_days),
            unit_name=request.POST.get("unit_name", "").strip() or None,
            practical_code=request.POST.get("practical_code", "").strip() or None,
            assigned_date=_parse_date(request.POST.get("assigned_date")),
        )
        messages.success(request, "Practical updated.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(
        f"{reverse('academics:faculty_workspace')}?tab=create&manage_subject_id={practical.subject_id}&practical_id={practical.id}"
    )


@permission_required("faculty.access")
@require_POST
def faculty_delete_practical(request, practical_id: int):
    practical = get_object_or_404(Practical, id=practical_id)
    subj_id = practical.subject_id
    if subj_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this practical.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")
    try:
        delete_practical(practical.id, request.user)
        messages.success(request, "Practical deleted.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:faculty_workspace')}?tab=create&manage_subject_id={subj_id}")


@permission_required("faculty.access")
@require_POST
def faculty_bulk_import_practicals(request):
    uploaded = request.FILES.get("excel_file")
    if not uploaded:
        messages.error(request, "Choose an Excel file to import.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")
    try:
        df = pd.read_excel(uploaded)
        summary = import_practicals_from_dataframe(df, request.user, request.user)
        messages.success(
            request,
            f"Imported {summary['imported']} practical(s); skipped {summary['skipped']}; failed {summary['failed']}.",
        )
    except Exception as exc:
        messages.error(request, f"Import failed: {exc}")
    return redirect(f"{reverse('academics:faculty_workspace')}?tab=create")


@permission_required("faculty.access")
def download_practical_template(request):
    data = build_practical_import_template()
    resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="practical_import_template.xlsx"'
    return resp


@permission_required("faculty.access")
@require_POST
def faculty_assign_practical(request):
    practical = get_object_or_404(Practical, id=int(request.POST["practical_id"]))
    if practical.subject_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this practical.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=assign")
    mode = request.POST.get("mode", "all")
    if mode == "all":
        student_ids = [int(x) for x in request.POST.getlist("all_eligible_ids")]
    else:
        student_ids = [int(x) for x in request.POST.getlist("student_ids")]
    if not student_ids:
        messages.error(request, "Select at least one student to assign.")
    else:
        created = assign_practical(practical, request.user, student_ids=student_ids)
        messages.success(request, f"Assigned practical to {created} student(s).")
    return redirect(
        f"{reverse('academics:faculty_workspace')}?tab=assign&subject_id={practical.subject_id}&practical_id={practical.id}"
    )
