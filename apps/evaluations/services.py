from __future__ import annotations

import re
from collections import defaultdict
import requests
from django.db import transaction

from apps.academics.models import Assignment, Subject
from apps.accounts.models import User
from apps.core.models import audit, utc_now
from apps.evaluations.models import Evaluation, SubjectHeaderConfig, Submission

GITHUB_REPO_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?$")
GITHUB_FILE_RE = re.compile(
    r"^https://(?:github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/blob/"
    r"|raw\.githubusercontent\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/)"
    r".+\.[A-Za-z0-9]+$"
)
VALID_GRADES = {"A", "B", "C", "D", "E", "F"}


def is_valid_github_url(url: str) -> bool:
    u = (url or "").strip()
    return bool(GITHUB_REPO_RE.match(u) or GITHUB_FILE_RE.match(u))


def github_url_type(url: str) -> str:
    return "file" if GITHUB_FILE_RE.match((url or "").strip()) else "repo"


def normalize_github_url(url: str) -> str:
    """Normalize owner/repo casing and trailing slash while keeping file path case."""
    u = (url or "").strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    return re.sub(
        r"^(https://(?:github\.com|raw\.githubusercontent\.com)/[^/]+/[^/]+)",
        lambda m: m.group(1).lower(),
        u,
        flags=re.IGNORECASE,
    )


def verify_github_url_reachable(url: str, timeout: int = 5) -> tuple[bool, str | None]:
    """Check if a GitHub repo or file URL is publicly reachable.

    Raises ValueError on HTTP 401/403/404/410 or redirect to GitHub login.
    Returns (True, warning_msg) on timeout, rate-limit (429), or 5xx network errors.
    """
    target = (url or "").strip()
    blob_match = re.match(r"^https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.*)$", target)
    if blob_match:
        owner, repo, branch, path = blob_match.groups()
        target = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"

    headers = {"User-Agent": "TPEMS-LinkChecker/1.0"}
    try:
        resp = requests.head(target, allow_redirects=True, timeout=timeout, headers=headers)
        if resp.status_code == 405:
            resp = requests.get(target, allow_redirects=True, timeout=timeout, stream=True, headers=headers)
            resp.close()

        final_url = getattr(resp, "url", "") or ""
        if resp.status_code in (401, 403) or final_url.startswith("https://github.com/login"):
            raise ValueError("This GitHub link appears to be private or restricted. Please make the repository public before submitting.")
        if resp.status_code in (404, 410):
            raise ValueError(f"GitHub repository or file not found (HTTP {resp.status_code}). Check your URL and ensure the repository is public.")
        if resp.status_code == 429 or resp.status_code >= 500:
            return True, f"GitHub returned HTTP {resp.status_code}; link reachability could not be verified right now."
        if 200 <= resp.status_code < 400:
            return True, None
        return True, f"GitHub returned unexpected status HTTP {resp.status_code}; please double-check your link."
    except ValueError:
        raise
    except requests.RequestException:
        return True, "Could not reach GitHub right now due to a network timeout. Submission saved, but please verify your link is public."


@transaction.atomic
def save_submission(
    assignment_id: int,
    github_url: str,
    actor: User | int,
    verify_reachable: bool = False,
    **fields,
) -> Submission:
    actor_id = actor.id if hasattr(actor, "id") else actor
    fields.pop("commit_hash", None)
    if not is_valid_github_url(github_url):
        raise ValueError(
            "Enter a valid GitHub URL (repository root or a direct file link like "
            "https://github.com/user/repo/blob/main/Solution.java)."
        )

    reachability_warning = None
    if verify_reachable:
        _, reachability_warning = verify_github_url_reachable(github_url)

    assignment = (
        Assignment.objects.select_related("student", "submission", "submission__evaluation")
        .filter(id=assignment_id)
        .first()
    )
    if not assignment:
        raise ValueError("Assignment not found.")
    if assignment.student and assignment.student.user_id != actor_id:
        raise ValueError("You can only submit your own assignment.")

    existing_sub = getattr(assignment, "submission", None)
    if assignment.status == "Evaluated" or (
        existing_sub is not None and hasattr(existing_sub, "evaluation") and existing_sub.evaluation is not None
    ):
        raise ValueError("Cannot edit a submission that has already been graded.")

    now = utc_now()
    is_late = now > assignment.deadline
    cleaned_url = github_url.strip()

    if existing_sub is None:
        submission = Submission.objects.create(
            assignment=assignment,
            github_url=cleaned_url,
            is_late=is_late,
            branch=fields.get("branch", "main") or "main",
            documentation=fields.get("documentation", "") or "",
            remarks=fields.get("remarks", "") or "",
        )
    else:
        submission = existing_sub
        submission.github_url = cleaned_url
        submission.is_late = is_late
        for key in ("branch", "documentation", "remarks"):
            if key in fields:
                setattr(submission, key, fields[key] or ("main" if key == "branch" else ""))
        submission.save()

    assignment.status = "Late" if submission.is_late else "Submitted"
    assignment.save(update_fields=["status"])
    audit(actor_id, "SUBMIT_REPOSITORY", "Assignment", assignment.id, f"[{github_url_type(cleaned_url)}] {submission.github_url}")
    submission._reachability_warning = reachability_warning
    return submission


def duplicate_submissions_map(practical_ids: list[int]) -> dict[int, list[dict]]:
    """Return {submission_id: [peer_info, ...]} for submissions sharing a normalized GitHub URL in the same practical."""
    if not practical_ids:
        return {}
    subs = list(
        Submission.objects.select_related("assignment", "assignment__student", "assignment__student__user")
        .filter(
            assignment__practical_id__in=practical_ids,
            assignment__student__user__is_active=True,
        )
    )
    groups: dict[tuple[int, str], list[Submission]] = defaultdict(list)
    for sub in subs:
        norm = normalize_github_url(sub.github_url)
        groups[(sub.assignment.practical_id, norm)].append(sub)

    result: dict[int, list[dict]] = {}
    for _, matching in groups.items():
        if len(matching) <= 1:
            continue
        for sub in matching:
            peers = [
                {
                    "submission_id": other.id,
                    "enrollment_no": other.assignment.student.enrollment_no,
                    "full_name": other.assignment.student.user.full_name,
                    "github_url": other.github_url,
                }
                for other in matching
                if other.id != sub.id
            ]
            if peers:
                result[sub.id] = peers
    return result


def find_duplicate_url_submissions(submission: Submission) -> list[dict]:
    return duplicate_submissions_map([submission.assignment.practical_id]).get(submission.id, [])


@transaction.atomic
def delete_submission(assignment_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    assignment = (
        Assignment.objects.select_related("student", "submission", "submission__evaluation")
        .filter(id=assignment_id)
        .first()
    )
    if not assignment:
        raise ValueError("Assignment not found.")
    if assignment.student and assignment.student.user_id != actor_id:
        raise ValueError("You can only delete your own submission.")

    submission = getattr(assignment, "submission", None)
    if submission is None:
        raise ValueError("No submission found to delete.")
    if assignment.status == "Evaluated" or (hasattr(submission, "evaluation") and submission.evaluation is not None):
        raise ValueError("Cannot delete a submission that has already been graded.")

    sub_id = submission.id
    url = submission.github_url
    submission.delete()
    assignment.status = "Assigned"
    assignment.save(update_fields=["status"])
    audit(actor_id, "DELETE_SUBMISSION", "Assignment", assignment.id, f"Deleted submission {sub_id}: {url}")


@transaction.atomic
def grade_submission(submission_id: int, evaluator: User | int, grade: str, remarks: str, suggestions: str) -> Evaluation:
    evaluator_id = evaluator.id if hasattr(evaluator, "id") else evaluator
    grade = (grade or "").strip().upper()
    if grade not in VALID_GRADES:
        raise ValueError("Grade must be one of A, B, C, D, E, or F.")

    submission = Submission.objects.select_related("assignment").filter(id=submission_id).first()
    if not submission:
        raise ValueError("Submission not found.")

    evaluation, _ = Evaluation.objects.update_or_create(
        submission=submission,
        defaults={
            "evaluator_id": evaluator_id,
            "grade": grade,
            "remarks": remarks or "",
            "suggestions": suggestions or "",
            "published": True,
            "evaluated_at": utc_now(),
        },
    )
    submission.assignment.status = "Evaluated"
    submission.assignment.save(update_fields=["status"])
    audit(evaluator_id, "PUBLISH_EVALUATION", "Submission", submission.id, grade)
    return evaluation


def submissions_for_faculty(faculty: User | int, subject_id: int | None = None) -> list[Submission]:
    faculty_id = faculty.id if hasattr(faculty, "id") else faculty
    qs = (
        Submission.objects.select_related(
            "assignment",
            "assignment__practical",
            "assignment__practical__subject",
            "assignment__student",
            "assignment__student__user",
            "evaluation",
        )
        .filter(
            assignment__practical__subject__faculty_subjects__faculty_id=faculty_id,
            assignment__status__in=["Submitted", "Late"],
            assignment__student__user__is_active=True,
        )
        .order_by("submitted_at")
    )
    if subject_id:
        qs = qs.filter(assignment__practical__subject_id=subject_id)
    return list(qs)


def submissions_for_examiner(subject_ids: list[int] | set[int], subject_id: int | None = None) -> list[Submission]:
    """Read-only viva queue including submitted, late, and evaluated work for active students."""
    if not subject_ids:
        return []
    qs = (
        Submission.objects.select_related(
            "assignment",
            "assignment__practical",
            "assignment__practical__subject",
            "assignment__student",
            "assignment__student__user",
            "evaluation",
            "evaluation__evaluator",
        )
        .filter(
            assignment__practical__subject_id__in=subject_ids,
            assignment__status__in=["Submitted", "Late", "Evaluated"],
            assignment__student__user__is_active=True,
        )
        .order_by(
            "assignment__practical__subject__code",
            "assignment__practical__practical_number",
            "assignment__student__enrollment_no",
        )
    )
    if subject_id:
        qs = qs.filter(assignment__practical__subject_id=subject_id)
    return list(qs)


def get_or_create_subject_header_config(subject_id: int, faculty_user: User | None = None) -> SubjectHeaderConfig:
    cfg = SubjectHeaderConfig.objects.filter(subject_id=subject_id).first()
    if cfg:
        return cfg

    subject = Subject.objects.select_related("department", "program").filter(id=subject_id).first()
    if not subject:
        raise ValueError(f"Subject id={subject_id} not found.")

    teacher_name = faculty_user.full_name if faculty_user else ""
    dept_name = subject.department.name if subject.department else "Department of Computer Science"
    prog_code = subject.program.code if subject.program else ""
    course_name = f"{prog_code} Semester-{subject.semester}" if prog_code else f"Semester-{subject.semester}"

    return SubjectHeaderConfig.objects.create(
        subject=subject,
        institution_name="Gujarat Vidyapith",
        department_name=dept_name,
        course_name=course_name,
        academic_year="2026-27",
        subject_teacher=teacher_name,
        subject_title=subject.name,
    )


def update_subject_header_config(subject_id: int, faculty_user: User | None = None, **fields) -> SubjectHeaderConfig:
    cfg = get_or_create_subject_header_config(subject_id, faculty_user=faculty_user)
    allowed = {
        "institution_name",
        "department_name",
        "course_name",
        "academic_year",
        "subject_teacher",
        "subject_title",
        "signature_image",
    }
    for key, val in fields.items():
        if key in allowed:
            setattr(cfg, key, val)
    cfg.save()
    return cfg
