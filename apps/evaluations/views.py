from __future__ import annotations

from collections import defaultdict

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.academics.models import Assignment
from apps.academics.services import external_examiner_subject_ids, faculty_subject_ids
from apps.core.models import utc_now
from apps.core.rbac import is_external_examiner, permission_required
from apps.evaluations.ai_service import analyze_code_with_sarvam, fetch_github_repository_code
from apps.evaluations.models import SubjectHeaderConfig, Submission
from apps.evaluations.services import (
    delete_submission,
    github_url_type,
    grade_submission,
    save_submission,
    update_subject_header_config,
)


@permission_required("student.access")
def student_practicals_view(request):
    student = getattr(request.user, "student", None)
    if not student:
        messages.error(request, "Your student profile is incomplete. Please contact the administrator.")
        return redirect("dashboard:home")

    assignments = list(
        Assignment.objects.select_related(
            "practical",
            "practical__subject",
            "practical__subject__program",
            "submission",
            "submission__evaluation",
        )
        .filter(student=student)
        .order_by("deadline", "id")
    )

    now = utc_now()
    by_subject: dict[int, list[dict]] = defaultdict(list)
    subject_meta: dict[int, object] = {}

    total = len(assignments)
    submitted_total = 0
    graded_total = 0

    for asgn in assignments:
        sub = getattr(asgn, "submission", None)
        ev = getattr(sub, "evaluation", None) if sub else None
        is_graded = (ev is not None) or (asgn.status == "Evaluated")
        is_published = bool(ev and ev.published)

        if sub:
            submitted_total += 1
        if is_published:
            graded_total += 1

        if asgn.status == "Submitted":
            badge_label, badge_class = "🟡 Submitted", "badge-submitted"
        elif asgn.status == "Late":
            badge_label, badge_class = "🔴 Late", "badge-late"
        elif is_published:
            badge_label, badge_class = "✅ Graded", "badge-graded"
        elif now > asgn.deadline and not sub:
            badge_label, badge_class = "⛔ Overdue", "badge-overdue"
        else:
            badge_label, badge_class = "🔵 Pending", "badge-pending"

        sort_order = 3 if is_published else (2 if sub else 1)
        subj = asgn.practical.subject
        subject_meta[subj.id] = subj
        by_subject[subj.id].append({
            "assignment": asgn,
            "practical": asgn.practical,
            "submission": sub,
            "evaluation": ev,
            "is_graded": is_graded,
            "is_published": is_published,
            "is_overdue": now > asgn.deadline and not sub,
            "deadline_passed": now > asgn.deadline,
            "badge_label": badge_label,
            "badge_class": badge_class,
            "url_type": github_url_type(sub.github_url) if sub else "",
            "sort_order": sort_order,
        })

    subject_groups = []
    for sid in sorted(subject_meta, key=lambda s: subject_meta[s].code):
        subj = subject_meta[sid]
        items = sorted(by_subject[sid], key=lambda x: (x["sort_order"], x["assignment"].deadline))
        s_total = len(items)
        s_sub = sum(1 for x in items if x["submission"] is not None)
        s_grad = sum(1 for x in items if x["is_published"])
        subject_groups.append({
            "subject": subj,
            "items": items,
            "total": s_total,
            "submitted": s_sub,
            "graded": s_grad,
            "pending": s_total - s_sub,
            "pct": round((s_sub / s_total) * 100) if s_total else 0,
        })

    return render(
        request,
        "student/practicals.html",
        {
            "student": student,
            "total": total,
            "pending": total - submitted_total,
            "submitted": submitted_total,
            "graded": graded_total,
            "subject_groups": subject_groups,
        },
    )


@permission_required("student.access")
@require_POST
def student_submit_practical(request, assignment_id: int):
    try:
        sub = save_submission(
            assignment_id=assignment_id,
            github_url=request.POST.get("github_url", ""),
            actor=request.user,
            verify_reachable=True,
            branch=request.POST.get("branch", "main"),
            documentation=request.POST.get("documentation", ""),
        )
        reach_warn = getattr(sub, "_reachability_warning", None)
        if reach_warn:
            messages.warning(request, reach_warn)
        if sub.is_late:
            messages.warning(request, "Late submission recorded ⚠️ Your submission was accepted but marked as late.")
        else:
            messages.success(request, "Submission recorded ✅")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("evaluations:student_practicals")


@permission_required("student.access")
@require_POST
def student_delete_submission(request, assignment_id: int):
    try:
        delete_submission(assignment_id=assignment_id, actor=request.user)
        messages.success(request, "Submission deleted.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("evaluations:student_practicals")


@permission_required("faculty.access")
@require_POST
def faculty_publish_evaluation(request, submission_id: int):
    if is_external_examiner(request.user):
        return HttpResponseForbidden("External Examiners have read-only viva access.")
    sub = get_object_or_404(Submission.objects.select_related("assignment__practical"), id=submission_id)
    if sub.assignment.practical.subject_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this submission.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=evaluate")
    grade = request.POST.get("grade", "").strip().upper()
    if sub.is_late and grade == "A":
        messages.error(request, "Grade A is not available for late submissions.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=evaluate&submission_id={submission_id}")
    try:
        grade_submission(
            submission_id=submission_id,
            evaluator=request.user,
            grade=grade,
            remarks=request.POST.get("remarks", ""),
            suggestions=request.POST.get("suggestions", ""),
        )
        messages.success(request, "Evaluation published.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('academics:faculty_workspace')}?tab=evaluate")


@permission_required("faculty.access")
@require_POST
def faculty_ai_analyze(request, submission_id: int):
    """HTMX endpoint: fetch GitHub code (file or repo) and run Sarvam AI analysis."""
    sub = get_object_or_404(
        Submission.objects.select_related("assignment__practical"),
        id=submission_id,
    )
    allowed_ids = (
        external_examiner_subject_ids(request.user)[0]
        if is_external_examiner(request.user)
        else faculty_subject_ids(request.user)
    )
    if sub.assignment.practical.subject_id not in allowed_ids:
        return render(request, "faculty/partials/ai_result.html", {"error": "Access denied."})

    # Extract strings before external HTTP calls so no long-lived query work remains open
    github_url = sub.github_url
    branch = sub.branch or "main"
    prac_title = sub.assignment.practical.title
    prac_desc = sub.assignment.practical.description or "No description provided."

    try:
        code_content = fetch_github_repository_code(github_url, branch=branch)
        ai_result = analyze_code_with_sarvam(
            practical_title=prac_title,
            practical_desc=prac_desc,
            code_content=code_content,
        )
        return render(
            request,
            "faculty/partials/ai_result.html",
            {
                "remarks": ai_result.get("remarks", ""),
                "suggestions": ai_result.get("suggestions", ""),
                "viva_questions": ai_result.get("viva_questions", []),
            },
        )
    except Exception as exc:
        return render(request, "faculty/partials/ai_result.html", {"error": str(exc)})


@permission_required("faculty.access")
@require_POST
def faculty_update_pdf_header(request, subject_id: int):
    if is_external_examiner(request.user):
        return HttpResponseForbidden("External Examiners have read-only viva access.")
    if subject_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this subject.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=pdf")
    update_subject_header_config(
        subject_id,
        faculty_user=request.user,
        institution_name=request.POST.get("institution_name", "").strip(),
        department_name=request.POST.get("department_name", "").strip(),
        course_name=request.POST.get("course_name", "").strip(),
        academic_year=request.POST.get("academic_year", "").strip(),
        subject_teacher=request.POST.get("subject_teacher", "").strip(),
        subject_title=request.POST.get("subject_title", "").strip(),
    )
    messages.success(request, "Header configuration saved successfully.")
    return redirect(f"{reverse('academics:faculty_workspace')}?tab=pdf&subject_id={subject_id}")


@permission_required("faculty.access")
@require_POST
def faculty_upload_signature(request, subject_id: int):
    if is_external_examiner(request.user):
        return HttpResponseForbidden("External Examiners have read-only viva access.")
    if subject_id not in faculty_subject_ids(request.user):
        messages.error(request, "You do not have access to this subject.")
        return redirect(f"{reverse('academics:faculty_workspace')}?tab=pdf")

    cfg = SubjectHeaderConfig.objects.filter(subject_id=subject_id).first()
    if request.POST.get("action") == "remove":
        if cfg and cfg.signature_image:
            cfg.signature_image.delete(save=False)
            cfg.signature_image = None
            cfg.save()
        messages.success(request, "Signature removed.")
    else:
        sig_file = request.FILES.get("signature_image")
        if not sig_file:
            messages.error(request, "Choose an image file to upload.")
        else:
            update_subject_header_config(subject_id, faculty_user=request.user, signature_image=sig_file)
            messages.success(request, "Signature saved!")
    return redirect(f"{reverse('academics:faculty_workspace')}?tab=pdf&subject_id={subject_id}")
