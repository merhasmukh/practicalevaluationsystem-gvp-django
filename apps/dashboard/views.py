from __future__ import annotations

import json
from collections import Counter

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from apps.academics.models import Assignment, Department, Practical, Subject
from apps.academics.services import external_examiner_subject_ids, faculty_subject_ids
from apps.accounts.models import User
from apps.core.rbac import get_active_view

GRADE_SCORE_MAP = {"O": 10, "A+": 9.5, "A": 9, "B+": 8, "B": 7, "C": 6, "D": 5, "E": 4, "F": 0}


def _score_to_grade(score: float) -> str:
    if score >= 9.5:
        return "A+"
    if score >= 8.5:
        return "A"
    if score >= 7.5:
        return "B+"
    if score >= 6.5:
        return "B"
    if score >= 5.5:
        return "C"
    return "F"


@login_required
def dashboard_home(request):
    user = request.user
    active_view = get_active_view(request)

    if active_view == "Student":
        student = getattr(user, "student", None)
        if not student:
            return render(request, "dashboard/student.html", {"missing_profile": True})

        assignments = list(
            Assignment.objects.select_related(
                "practical",
                "practical__subject",
                "submission",
                "submission__evaluation",
            )
            .filter(student=student)
            .order_by("deadline")
        )
        submitted = [a for a in assignments if hasattr(a, "submission") and a.submission is not None]
        pending = [a for a in assignments if not (hasattr(a, "submission") and a.submission is not None)]
        graded = [
            a for a in submitted
            if hasattr(a.submission, "evaluation") and a.submission.evaluation is not None
        ]
        return render(
            request,
            "dashboard/student.html",
            {
                "student": student,
                "assignments": assignments,
                "submitted": submitted,
                "pending": pending,
                "graded": graded,
            },
        )

    # Faculty & Administrator dashboards
    view_mode = request.GET.get("view", "tracking")
    search_term = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "All")

    base_qs = Assignment.objects.select_related(
        "practical",
        "practical__subject",
        "practical__subject__department",
        "practical__created_by",
        "student",
        "student__user",
        "submission",
        "submission__evaluation",
    ).filter(student__user__is_active=True).order_by("deadline", "id")

    subject_stats = []
    if active_view in {"Faculty", "External Examiner"}:
        if active_view == "External Examiner":
            subj_ids, _ = external_examiner_subject_ids(user)
        else:
            subj_ids = faculty_subject_ids(user)
        base_qs = base_qs.filter(practical__subject_id__in=subj_ids)

        stats_map: dict[str, dict] = {}
        for a in base_qs:
            label = f"{a.practical.subject.code} - {a.practical.subject.name}"
            row = stats_map.setdefault(label, {"subject": label, "graded": 0, "pending_eval": 0, "pending_sub": 0})
            sub = getattr(a, "submission", None)
            if sub is not None:
                ev = getattr(sub, "evaluation", None)
                if ev is not None and ev.published:
                    row["graded"] += 1
                else:
                    row["pending_eval"] += 1
            else:
                row["pending_sub"] += 1
        subject_stats = list(stats_map.values())

    filtered_qs = base_qs
    if status_filter != "All":
        filtered_qs = filtered_qs.filter(status=status_filter)
    if search_term:
        filtered_qs = filtered_qs.filter(
            Q(practical__title__icontains=search_term)
            | Q(practical__subject__code__icontains=search_term)
            | Q(practical__subject__name__icontains=search_term)
            | Q(student__enrollment_no__icontains=search_term)
            | Q(student__user__full_name__icontains=search_term)
            | Q(status__icontains=search_term)
        )

    paginator = Paginator(filtered_qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    ctx: dict = {
        "active_view": active_view,
        "view_mode": view_mode if active_view == "Administrator" else "tracking",
        "search_term": search_term,
        "status_filter": status_filter,
        "subject_stats": subject_stats,
        "page_obj": page_obj,
        "agg_graded": sum(r["graded"] for r in subject_stats),
        "agg_pending_eval": sum(r["pending_eval"] for r in subject_stats),
        "agg_pending_sub": sum(r["pending_sub"] for r in subject_stats),
    }

    if active_view == "Administrator" and view_mode == "analytics":
        all_items = list(base_qs)
        evaluations = [
            a.submission.evaluation
            for a in all_items
            if hasattr(a, "submission") and a.submission and hasattr(a.submission, "evaluation") and a.submission.evaluation
        ]
        scores = [GRADE_SCORE_MAP.get(str(ev.grade).upper(), 0.0) for ev in evaluations]
        avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0
        pass_count = sum(1 for ev in evaluations if str(ev.grade).upper() != "F")
        pass_pct = round((pass_count / len(evaluations)) * 100, 1) if evaluations else 0.0
        fail_pct = round(100 - pass_pct, 1) if evaluations else 0.0
        grade_counts = Counter(str(ev.grade).upper() for ev in evaluations)
        grade_order = ["A", "B", "C", "D", "E", "F"]
        status_counts = Counter(a.status for a in all_items)

        ctx.update({
            "avg_grade": _score_to_grade(avg_score) if evaluations else "-",
            "highest_grade": max([str(ev.grade).upper() for ev in evaluations], key=lambda g: GRADE_SCORE_MAP.get(g, 0), default="-"),
            "lowest_grade": min([str(ev.grade).upper() for ev in evaluations], key=lambda g: GRADE_SCORE_MAP.get(g, 0), default="-"),
            "pass_pct": f"{pass_pct:.1f}%",
            "fail_pct": f"{fail_pct:.1f}%",
            "total_records": len(all_items),
            "submitted_count": sum(1 for a in all_items if hasattr(a, "submission") and a.submission is not None),
            "evaluated_count": len(evaluations),
            "grade_chart_json": json.dumps({"labels": grade_order, "values": [grade_counts.get(g, 0) for g in grade_order]}),
            "status_chart_json": json.dumps({"labels": list(status_counts.keys()), "values": list(status_counts.values())}),
        })

    return render(request, "dashboard/home.html", ctx)
