from __future__ import annotations

import re
import secrets
from datetime import date, datetime, time, timedelta
from io import BytesIO

import pandas as pd
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q

from apps.academics.models import (
    Assignment,
    Department,
    FacultySubject,
    Practical,
    Program,
    Subject,
)
from apps.accounts.models import Student, User
from apps.accounts.services import ensure_role, hash_password
from apps.core.models import audit, utc_now

GVP_STUDENT_EMAIL_RE = re.compile(r"^(\d{9}|\d{12})\.gvp@gujaratvidyapith\.org$", re.IGNORECASE)
ENROLLMENT_NO_RE = re.compile(r"^(\d{9}|\d{12})$")
VALID_GRADES = {"A", "B", "C", "D", "E", "F"}
PRACTICAL_IMPORT_REQUIRED_COLUMNS = ["Subject Code", "Practical Title"]


# ── Faculty Subject Scoping ──────────────────────────────────────────────────

def subjects_for_faculty(faculty: User | int) -> list[Subject]:
    faculty_id = faculty.id if hasattr(faculty, "id") else faculty
    return list(
        Subject.objects.select_related("department", "program")
        .filter(faculty_subjects__faculty_id=faculty_id)
        .order_by("code")
    )


def faculty_subject_ids(faculty: User | int) -> set[int]:
    faculty_id = faculty.id if hasattr(faculty, "id") else faculty
    return set(FacultySubject.objects.filter(faculty_id=faculty_id).values_list("subject_id", flat=True))


def external_examiner_subjects(examiner: User | int) -> tuple[list[Subject], bool]:
    """Return (subjects, is_assigned_scoped) for an External Examiner.

    If Admin assigned subjects to this examiner, scope to those; otherwise
    allow read-only browsing across all subjects.
    """
    assigned = subjects_for_faculty(examiner)
    if assigned:
        return assigned, True
    all_subjects = list(Subject.objects.select_related("department", "program").order_by("code"))
    return all_subjects, False


def external_examiner_subject_ids(examiner: User | int) -> tuple[set[int], bool]:
    assigned = faculty_subject_ids(examiner)
    if assigned:
        return assigned, True
    return set(Subject.objects.values_list("id", flat=True)), False


@transaction.atomic
def assign_faculty_subjects(faculty: User | int, subject_ids: list[int], actor: User | int) -> None:
    faculty_id = faculty.id if hasattr(faculty, "id") else faculty
    actor_id = actor.id if hasattr(actor, "id") else actor
    deduped = list(dict.fromkeys(int(s) for s in subject_ids))
    current = faculty_subject_ids(faculty_id)
    to_add = [sid for sid in deduped if sid not in current]
    to_remove = [sid for sid in current if sid not in deduped]
    for sid in to_add:
        FacultySubject.objects.create(faculty_id=faculty_id, subject_id=sid, assigned_by_id=actor_id)
    if to_remove:
        FacultySubject.objects.filter(faculty_id=faculty_id, subject_id__in=to_remove).delete()
    if to_add or to_remove:
        audit(actor_id, "UPDATE_FACULTY_SUBJECTS", "User", faculty_id, f"Subjects: +{to_add} -{to_remove}")


# ── Practical Management ─────────────────────────────────────────────────────

def next_practical_number(subject_id: int) -> int:
    current = Practical.objects.filter(subject_id=subject_id).aggregate(m=Max("practical_number"))["m"]
    return (current or 0) + 1


def faculty_practicals(faculty: User | int, subject_id: int | None = None) -> list[Practical]:
    faculty_id = faculty.id if hasattr(faculty, "id") else faculty
    qs = Practical.objects.select_related("subject", "subject__program", "subject__department").filter(
        subject__faculty_subjects__faculty_id=faculty_id
    )
    if subject_id:
        qs = qs.filter(subject_id=subject_id)
    return list(qs.order_by("subject__code", "practical_number"))


@transaction.atomic
def create_practical(
    subject_id: int,
    title: str,
    description: str,
    grade: str,
    submission_date: date | None,
    creator: User | int,
    learning_outcome: str = "",
    difficulty: str = "Medium",
    unit_name: str | None = None,
    practical_code: str | None = None,
    assigned_date: date | None = None,
) -> Practical:
    creator_id = creator.id if hasattr(creator, "id") else creator
    if not title or not title.strip():
        raise ValueError("Practical title is required.")
    if submission_date is None:
        raise ValueError("Submission due date is required.")
    grade = (grade or "A").strip().upper()
    if grade not in VALID_GRADES:
        raise ValueError("Grade must be one of A, B, C, D, E, or F.")
    difficulty = (difficulty or "Medium").strip()
    if difficulty not in {"Easy", "Medium", "Hard"}:
        raise ValueError("Difficulty must be Easy, Medium, or Hard.")

    practical = Practical.objects.create(
        subject_id=subject_id,
        practical_number=next_practical_number(subject_id),
        title=title.strip(),
        description=description or "",
        learning_outcome=learning_outcome or "",
        difficulty=difficulty,
        max_marks=100,
        grade=grade,
        submission_date=submission_date,
        unit_name=(unit_name or "").strip() or None,
        practical_code=(practical_code or "").strip() or None,
        assigned_date=assigned_date or None,
        created_by_id=creator_id,
    )
    audit(creator_id, "CREATE_PRACTICAL", "Practical", practical.id, f"{subject_id}:{practical.title}")
    return practical


@transaction.atomic
def update_practical(practical_id: int, actor: User | int, **fields) -> Practical:
    actor_id = actor.id if hasattr(actor, "id") else actor
    practical = Practical.objects.filter(id=practical_id).first()
    if not practical:
        raise ValueError("Practical not found.")

    if "subject_id" in fields and int(fields["subject_id"]) != practical.subject_id:
        raise ValueError("A practical cannot be moved to another subject after creation.")

    if "title" in fields:
        new_title = (fields["title"] or "").strip()
        if not new_title:
            raise ValueError("Practical title is required.")
        practical.title = new_title

    if "difficulty" in fields:
        difficulty = (fields["difficulty"] or "").strip()
        if difficulty not in {"Easy", "Medium", "Hard"}:
            raise ValueError("Difficulty must be Easy, Medium, or Hard.")
        practical.difficulty = difficulty

    if "max_marks" in fields:
        max_marks = int(fields["max_marks"])
        if max_marks <= 0:
            raise ValueError("Max marks must be greater than zero.")
        practical.max_marks = max_marks

    if "submission_days" in fields:
        submission_days = int(fields["submission_days"])
        if submission_days <= 0:
            raise ValueError("Submission days must be greater than zero.")
        practical.submission_days = submission_days

    if "practical_number" in fields:
        pnum = int(fields["practical_number"])
        if pnum <= 0:
            raise ValueError("Practical number must be at least 1.")
        if pnum != practical.practical_number:
            if Practical.objects.filter(subject_id=practical.subject_id, practical_number=pnum).exclude(id=practical.id).exists():
                raise ValueError(f"Practical number P{pnum} already exists for this subject.")
            practical.practical_number = pnum

    if "grade" in fields:
        grade = (fields["grade"] or "").strip().upper()
        if grade not in VALID_GRADES:
            raise ValueError("Grade must be one of A, B, C, D, E, or F.")
        practical.grade = grade

    for key in ("description", "learning_outcome", "unit_name", "practical_code", "assigned_date"):
        if key in fields:
            setattr(practical, key, fields[key])

    if "submission_date" in fields:
        new_submission_date = fields["submission_date"]
        if new_submission_date is None:
            raise ValueError("Submission due date is required.")
        practical.submission_date = new_submission_date
        new_deadline = datetime.combine(new_submission_date, time.max)
        assignments = list(
            Assignment.objects.select_related("submission", "submission__evaluation").filter(practical=practical)
        )
        for assignment in assignments:
            assignment.deadline = new_deadline
            assignment.save(update_fields=["deadline"])
            sub = getattr(assignment, "submission", None)
            if sub is not None:
                submitted_at = sub.submitted_at or utc_now()
                is_late = submitted_at > new_deadline
                sub.is_late = is_late
                sub.save(update_fields=["is_late"])
                ev = getattr(sub, "evaluation", None)
                is_evaluated = assignment.status == "Evaluated" or (ev is not None and ev.published)
                if not is_evaluated:
                    assignment.status = "Late" if is_late else "Submitted"
                    assignment.save(update_fields=["status"])

    practical.save()
    audit(actor_id, "UPDATE_PRACTICAL", "Practical", practical.id, f"{practical.subject_id}:{practical.title}")
    return practical


@transaction.atomic
def delete_practical(practical_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    practical = Practical.objects.prefetch_related("assignments__submission").filter(id=practical_id).first()
    if not practical:
        raise ValueError("Practical not found.")
    for assignment in practical.assignments.all():
        if hasattr(assignment, "submission") and assignment.submission is not None:
            raise ValueError("Cannot delete a practical that already has student submissions.")
    audit(actor_id, "DELETE_PRACTICAL", "Practical", practical.id, f"{practical.subject_id}:{practical.title}")
    practical.delete()


@transaction.atomic
def assign_practical(practical: Practical, actor: User | int, student_ids: list[int] | None = None) -> int:
    actor_id = actor.id if hasattr(actor, "id") else actor
    qs = Student.objects.filter(user__is_active=True)
    if student_ids is not None:
        qs = qs.filter(id__in=student_ids)
    students = list(qs)
    existing = set(Assignment.objects.filter(practical=practical).values_list("student_id", flat=True))
    deadline = (
        datetime.combine(practical.submission_date, time.max)
        if practical.submission_date
        else utc_now() + timedelta(days=practical.submission_days)
    )
    to_create = [
        Assignment(practical=practical, student=student, deadline=deadline)
        for student in students
        if student.id not in existing
    ]
    Assignment.objects.bulk_create(to_create)
    created = len(to_create)
    audit(actor_id, "ASSIGN_PRACTICAL", "Practical", practical.id, f"Assigned to {created} students")
    return created


# ── Master Data CRUD & Guards ────────────────────────────────────────────────

def create_program(
    code: str,
    name: str,
    duration_months: int = 24,
    total_semesters: int = 4,
    department_id: int | None = None,
    actor: User | int = 0,
) -> Program:
    actor_id = actor.id if hasattr(actor, "id") else actor
    code = (code or "").strip().upper()
    name = (name or "").strip()
    if not code or not name:
        raise ValueError("Programme code and name are required.")
    if Program.objects.filter(Q(code=code) | Q(name=name)).exists():
        raise ValueError("A programme with that code or name already exists.")
    program = Program.objects.create(
        code=code,
        name=name,
        duration_months=int(duration_months),
        total_semesters=int(total_semesters),
        department_id=department_id or None,
    )
    audit(actor_id or None, "CREATE_PROGRAM", "Program", program.id, f"{code}:{name}")
    return program


def update_program(program_id: int, actor: User | int, **fields) -> Program:
    actor_id = actor.id if hasattr(actor, "id") else actor
    program = Program.objects.filter(id=program_id).first()
    if not program:
        raise ValueError("Programme not found.")
    if "code" in fields:
        new_code = (fields["code"] or "").strip().upper()
        if not new_code:
            raise ValueError("Programme code is required.")
        if Program.objects.filter(code=new_code).exclude(id=program.id).exists():
            raise ValueError("That programme code is already in use.")
        program.code = new_code
    if "name" in fields:
        new_name = (fields["name"] or "").strip()
        if not new_name:
            raise ValueError("Programme name is required.")
        if Program.objects.filter(name=new_name).exclude(id=program.id).exists():
            raise ValueError("That programme name is already in use.")
        program.name = new_name
    if "duration_months" in fields:
        program.duration_months = int(fields["duration_months"])
    if "total_semesters" in fields:
        program.total_semesters = int(fields["total_semesters"])
    if "department_id" in fields:
        program.department_id = fields["department_id"] or None
    program.save()
    audit(actor_id or None, "UPDATE_PROGRAM", "Program", program.id, f"{program.code}:{program.name}")
    return program


def delete_program(program_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    program = Program.objects.filter(id=program_id).first()
    if not program:
        raise ValueError("Programme not found.")
    student_count = program.students.count()
    if student_count:
        raise ValueError(f"Cannot delete a programme that has {student_count} enrolled student(s).")
    audit(actor_id or None, "DELETE_PROGRAM", "Program", program.id, f"{program.code}:{program.name}")
    program.delete()


@transaction.atomic
def bulk_assign_subjects_to_program(
    subject_ids: list[int], program_id: int, semester: int | None = None, actor: User | int = 0
) -> int:
    actor_id = actor.id if hasattr(actor, "id") else actor
    program = Program.objects.filter(id=program_id).first()
    if not program:
        raise ValueError("Programme not found.")
    updated = 0
    for subject in Subject.objects.filter(id__in=subject_ids):
        subject.program = program
        if program.department_id:
            subject.department_id = program.department_id
        if semester is not None and int(semester) > 0:
            subject.semester = int(semester)
        subject.save()
        updated += 1
    if updated > 0:
        audit(actor_id or None, "BULK_ASSIGN_SUBJECTS_PROGRAM", "Program", program.id, f"Assigned {updated} subjects")
    return updated


def delete_department(department_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    dept = Department.objects.filter(id=department_id).first()
    if not dept:
        raise ValueError("Department not found.")
    subject_count = dept.subjects.count()
    if subject_count:
        raise ValueError(f"Cannot delete a department that still has {subject_count} subject(s). Move or delete them first.")
    audit(actor_id or None, "DELETE_DEPARTMENT", "Department", dept.id, dept.code)
    dept.delete()


def delete_subject(subject_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    subject = Subject.objects.filter(id=subject_id).first()
    if not subject:
        raise ValueError("Subject not found.")
    if subject.practicals.exists():
        raise ValueError("Cannot delete a subject that still has practicals. Delete its practicals first.")
    if subject.faculty_subjects.exists():
        raise ValueError("Cannot delete a subject that is assigned to faculty. Unassign it first.")
    audit(actor_id or None, "DELETE_SUBJECT", "Subject", subject.id, subject.code)
    subject.delete()


def delete_user(user_id: int, actor: User | int) -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    if int(user_id) == int(actor_id):
        raise ValueError("You cannot delete your own account.")
    user = User.objects.filter(id=user_id).first()
    if not user:
        raise ValueError("User not found.")
    if user.created_practicals.exists():
        raise ValueError("Cannot delete a faculty member who created practicals. Deactivate the account instead.")
    if hasattr(user, "student"):
        raise ValueError("Cannot delete a user with a linked student profile. Deactivate the account instead.")
    if user.evaluations_given.exists():
        raise ValueError("Cannot delete a user who published evaluations. Deactivate the account instead.")
    audit(actor_id or None, "DELETE_USER", "User", user.id, user.username)
    user.delete()


@transaction.atomic
def set_user_active_status(user_id: int, is_active: bool, actor: User | int) -> User:
    actor_id = actor.id if hasattr(actor, "id") else actor
    if int(user_id) == int(actor_id) and not is_active:
        raise ValueError("You cannot deactivate your own account.")
    user = User.objects.filter(id=user_id).first()
    if not user:
        raise ValueError("User not found.")
    user.is_active = bool(is_active)
    user.save(update_fields=["is_active"])
    action = "ACTIVATE_USER" if user.is_active else "DEACTIVATE_USER"
    audit(actor_id or None, action, "User", user.id, user.username)
    return user


@transaction.atomic
def bulk_set_students_active_status(user_ids: list[int], is_active: bool, actor: User | int) -> int:
    actor_id = actor.id if hasattr(actor, "id") else actor
    cleaned_ids = list(dict.fromkeys(int(uid) for uid in user_ids))
    if not cleaned_ids:
        raise ValueError("Select at least one student.")
    if not is_active and actor_id in cleaned_ids:
        raise ValueError("You cannot deactivate your own account.")
    qs = User.objects.filter(id__in=cleaned_ids, student__isnull=False)
    updated = qs.update(is_active=bool(is_active))
    action = "BULK_ACTIVATE_STUDENTS" if is_active else "BULK_DEACTIVATE_STUDENTS"
    audit(actor_id or None, action, "User", None, f"count={updated}, ids={cleaned_ids}")
    return updated


@transaction.atomic
def promote_students_semester(
    program_id: int,
    from_semester: int,
    actor: User | int,
    student_ids: list[int] | None = None,
) -> dict[str, int]:
    actor_id = actor.id if hasattr(actor, "id") else actor
    program = Program.objects.filter(id=program_id).first()
    if not program:
        raise ValueError("Programme not found.")
    from_semester = int(from_semester)
    if from_semester < 1 or from_semester > program.total_semesters:
        raise ValueError(f"Semester must be between 1 and {program.total_semesters} for {program.code}.")

    qs = Student.objects.select_related("user").filter(
        Q(program_ref_id=program.id) | (Q(program_ref__isnull=True) & Q(program=program.code)),
        semester=from_semester,
        user__is_active=True,
    )
    if student_ids is not None:
        cleaned = [int(sid) for sid in student_ids]
        if not cleaned:
            raise ValueError("Select at least one student to promote.")
        qs = qs.filter(id__in=cleaned)

    students = list(qs)
    if not students:
        raise ValueError(f"No active students found in {program.code} Semester {from_semester}.")

    if from_semester < program.total_semesters:
        next_sem = from_semester + 1
        stu_pks = [s.id for s in students]
        Student.objects.filter(id__in=stu_pks).update(
            semester=next_sem,
            program=program.code,
            program_ref=program,
        )
        audit(
            actor_id or None,
            "PROMOTE_SEMESTER",
            "Program",
            program.id,
            f"{program.code}: Sem {from_semester} -> Sem {next_sem} ({len(stu_pks)} students)",
        )
        return {"promoted": len(stu_pks), "graduated_deactivated": 0, "to_semester": next_sem}

    user_pks = [s.user_id for s in students]
    User.objects.filter(id__in=user_pks).update(is_active=False)
    audit(
        actor_id or None,
        "GRADUATE_DEACTIVATE_STUDENTS",
        "Program",
        program.id,
        f"{program.code}: Sem {from_semester} graduated/deactivated ({len(user_pks)} students)",
    )
    return {"promoted": 0, "graduated_deactivated": len(user_pks), "to_semester": from_semester}


# ── Progress Queries (Aggregated, Zero N+1) ──────────────────────────────────

def get_student_subject_progress(subject_id: int, student_id: int | None = None) -> list[dict]:
    practicals = list(Practical.objects.filter(subject_id=subject_id))
    total = len(practicals)
    if total == 0:
        return []

    qs = Assignment.objects.filter(
        practical__subject_id=subject_id,
        student__user__is_active=True,
    ).select_related(
        "student", "student__user", "submission", "submission__evaluation"
    )
    if student_id:
        qs = qs.filter(student_id=student_id)

    by_student: dict[int, dict] = {}
    for asgn in qs:
        stu = asgn.student
        entry = by_student.setdefault(
            stu.id,
            {
                "student_id": stu.id,
                "enrollment_no": stu.enrollment_no,
                "full_name": stu.user.full_name if stu.user else "-",
                "total": total,
                "submitted": 0,
                "graded": 0,
                "pending": total,
                "completion_pct": 0,
            },
        )
        sub = getattr(asgn, "submission", None)
        if sub is not None:
            entry["submitted"] += 1
            ev = getattr(sub, "evaluation", None)
            if ev is not None and ev.published:
                entry["graded"] += 1

    for entry in by_student.values():
        entry["pending"] = max(total - entry["submitted"], 0)
        entry["completion_pct"] = round((entry["submitted"] / total) * 100) if total else 0

    return sorted(by_student.values(), key=lambda r: r["enrollment_no"])


# ── Bulk Excel Imports ───────────────────────────────────────────────────────

def build_bulk_import_template(user_type: str) -> bytes:
    templates = {
        "student": pd.DataFrame([
            {
                "Enrollment No.": "250160450310",
                "Student Name": "Student Name",
                "Email": "250160450310.gvp@gujaratvidyapith.org",
                "Programme": "MCA",
                "Semester": 1,
            }
        ]),
        "faculty": pd.DataFrame([
            {
                "Faculty ID": "F1001",
                "Name": "Faculty Name",
                "Email": "faculty@example.com",
                "Mobile": "9876543210",
                "Department": "Computer Science",
                "Designation": "Assistant Professor",
            }
        ]),
        "admin": pd.DataFrame([
            {
                "Employee ID": "A1001",
                "Name": "Admin Name",
                "Email": "admin@example.com",
                "Mobile": "9876543210",
                "Role": "Administrator",
            }
        ]),
    }
    if user_type not in templates:
        raise ValueError("Unsupported import type")
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        templates[user_type].to_excel(writer, index=False, sheet_name="Import")
    return buf.getvalue()


def validate_bulk_user_import(rows: pd.DataFrame, user_type: str) -> list[dict[str, object]]:
    if user_type not in {"student", "faculty", "admin"}:
        raise ValueError("Unsupported import type")

    if user_type == "student":
        cols = set(rows.columns)
        missing = []
        if not ({"Enrollment No.", "Enrollment No", "Enrollment"} & cols):
            missing.append("Enrollment No.")
        if not ({"Student Name", "Name"} & cols):
            missing.append("Student Name")
        if "Email" not in cols:
            missing.append("Email")
        if not ({"Programme", "Program", "Course"} & cols):
            missing.append("Programme")
        if "Semester" not in cols:
            missing.append("Semester")
        if missing:
            raise ValueError(f"Missing columns: {', '.join(missing)}")
    else:
        required_cols = {
            "faculty": ["Faculty ID", "Name", "Email", "Mobile", "Department", "Designation"],
            "admin": ["Employee ID", "Name", "Email", "Mobile", "Role"],
        }[user_type]
        missing = [c for c in required_cols if c not in rows.columns]
        if missing:
            raise ValueError(f"Missing columns: {', '.join(missing)}")

    existing_usernames = set(User.objects.values_list("username", flat=True))
    existing_emails = {e.lower() for e in User.objects.values_list("email", flat=True)}
    all_programs = list(Program.objects.all())
    programme_by_id = {p.code.lower(): p for p in all_programs}
    programme_by_id.update({p.name.lower(): p for p in all_programs})

    seen_enrollment: set[str] = set()
    seen_email: set[str] = set()
    seen_emp: set[str] = set()
    preview: list[dict[str, object]] = []

    for index, row in rows.fillna("").iterrows():
        record: dict[str, object] = {
            "row": index + 2,
            "status": "Ready",
            "reason": "Ready to import",
            "ready": True,
            "duplicate": False,
        }
        values = {k: str(v).strip() for k, v in row.items()}
        if not any(values.values()):
            record.update({"status": "Error", "reason": "Empty row", "ready": False})
            preview.append(record)
            continue

        if user_type == "student":
            enrollment = values.get("Enrollment No.") or values.get("Enrollment No") or values.get("Enrollment", "")
            student_name = values.get("Student Name") or values.get("Name", "")
            email = values.get("Email", "")
            programme = values.get("Programme") or values.get("Program") or values.get("Course", "")
            semester_raw = values.get("Semester", "")
            errors: list[str] = []

            if not enrollment:
                errors.append("Missing Enrollment No. (required)")
            elif not ENROLLMENT_NO_RE.match(enrollment):
                errors.append(f"Enrollment No. '{enrollment}' must be 9 or 12 digits")
            elif enrollment in seen_enrollment or enrollment in existing_usernames:
                record.update({"status": "Warning", "reason": "Duplicate Enrollment No", "ready": False, "duplicate": True})
            else:
                seen_enrollment.add(enrollment)

            if not student_name:
                errors.append("Missing Student Name")

            if not email:
                errors.append("Missing Email (required)")
            else:
                em = GVP_STUDENT_EMAIL_RE.match(email)
                if not em:
                    errors.append(f"Student email '{email}' must match '<9-or-12-digit>.gvp@gujaratvidyapith.org'")
                elif enrollment and ENROLLMENT_NO_RE.match(enrollment) and em.group(1) != enrollment:
                    errors.append(f"Email enrollment ({em.group(1)}) does not match Enrollment No. ({enrollment})")
                elif email.lower() in seen_email or email.lower() in existing_emails:
                    record.update({"status": "Warning", "reason": "Duplicate Email", "ready": False, "duplicate": True})
                else:
                    seen_email.add(email.lower())

            if not programme:
                errors.append("Missing Programme")
            elif programme.lower() not in programme_by_id:
                errors.append(f"Programme '{programme}' does not exist")
            elif semester_raw:
                try:
                    sem_int = int(float(semester_raw))
                    matched = programme_by_id[programme.lower()]
                    if sem_int > matched.total_semesters:
                        errors.append(f"Semester {sem_int} exceeds {matched.total_semesters} for {matched.code}")
                except (ValueError, TypeError):
                    pass

            if not semester_raw:
                errors.append("Missing Semester")
            else:
                try:
                    sem_int = int(float(semester_raw))
                    if not 1 <= sem_int <= 12:
                        errors.append("Semester must be between 1 and 12")
                except (ValueError, TypeError):
                    errors.append("Semester must be a valid number")

            if errors:
                record.update({"status": "Error", "reason": "; ".join(errors), "ready": False})
        else:
            id_col = "Faculty ID" if user_type == "faculty" else "Employee ID"
            emp_id = values.get(id_col, "")
            name = values.get("Name", "")
            email = values.get("Email", "")
            if not (emp_id or name or email):
                record.update({"status": "Error", "reason": "Missing mandatory fields", "ready": False})
                preview.append(record)
                continue
            if not emp_id:
                record.update({"status": "Error", "reason": f"Missing {id_col}", "ready": False})
            elif emp_id in seen_emp or emp_id in existing_usernames:
                record.update({"status": "Warning", "reason": f"Duplicate {id_col}", "ready": False, "duplicate": True})
            else:
                seen_emp.add(emp_id)
            if email.lower() in seen_email or email.lower() in existing_emails:
                record.update({"status": "Warning", "reason": "Duplicate Email", "ready": False, "duplicate": True})
            else:
                seen_email.add(email.lower())

        preview.append(record)
    return preview


def import_bulk_users_from_dataframe(rows: pd.DataFrame, user_type: str, actor: User | int) -> dict[str, int]:
    actor_id = actor.id if hasattr(actor, "id") else actor
    preview = validate_bulk_user_import(rows, user_type)
    summary = {"imported": 0, "updated": 0, "skipped": 0, "failed": 0}
    role_name = {"student": "Student", "faculty": "Faculty", "admin": "Administrator"}[user_type]
    role = ensure_role(role_name)

    for index, row in rows.fillna("").iterrows():
        if not preview[index].get("ready", False):
            summary["skipped"] += 1
            continue
        values = {k: str(v).strip() for k, v in row.items()}
        try:
            with transaction.atomic():
                if user_type == "student":
                    username = values.get("Enrollment No.") or values.get("Enrollment No") or values.get("Enrollment", "")
                    full_name = values.get("Student Name") or values.get("Name", "")
                elif user_type == "faculty":
                    username = values.get("Faculty ID") or values.get("Email", "")
                    full_name = values.get("Name", "")
                else:
                    username = values.get("Employee ID") or values.get("Email", "")
                    full_name = values.get("Name", "")
                email = values.get("Email", "").lower()
                if not username or not email or not full_name:
                    summary["failed"] += 1
                    continue
                if User.objects.filter(Q(username=username) | Q(email__iexact=email)).exists():
                    summary["skipped"] += 1
                    continue
                user = User.objects.create(
                    username=username,
                    full_name=full_name,
                    email=email,
                    password=hash_password(f"Tmp!{secrets.token_urlsafe(8)}"),
                    role=role,
                    is_active=True,
                )
                if user_type == "student":
                    try:
                        semester = int(float(values.get("Semester", "1")))
                    except (ValueError, TypeError):
                        semester = 1
                    course_val = values.get("Programme") or values.get("Program") or values.get("Course", "MCA")
                    prog = Program.objects.filter(Q(code=course_val) | Q(name=course_val)).first()
                    Student.objects.create(
                        user=user,
                        enrollment_no=username,
                        semester=semester,
                        program=prog.code if prog else course_val,
                        program_ref=prog,
                    )
                audit(actor_id, "BULK_IMPORT", "User", user.id, f"{user_type}:{username}")
                summary["imported"] += 1
        except Exception:
            summary["failed"] += 1
    return summary


def build_subject_import_template() -> bytes:
    template = pd.DataFrame([
        {
            "Subject Code": "010101010101",
            "Subject Name": "Database Management Systems",
            "Semester": 3,
            "Course": "MCA",
            "Department": "Computer Science",
            "Credits": 4,
            "Subject Type": "Theory",
            "Status": "Active",
        }
    ])
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        template.to_excel(writer, index=False, sheet_name="Subjects")
    return buf.getvalue()


def validate_subject_import(rows: pd.DataFrame) -> list[dict[str, object]]:
    required_cols = ["Subject Code", "Subject Name", "Semester", "Course", "Department", "Credits", "Subject Type", "Status"]
    missing = [c for c in required_cols if c not in rows.columns]
    if missing:
        raise ValueError(f"Missing columns: {', '.join(missing)}")

    dept_lookup = {d.code.lower(): d.id for d in Department.objects.all()} | {d.name.lower(): d.id for d in Department.objects.all()}
    prog_lookup = {p.code.lower(): p.id for p in Program.objects.all()} | {p.name.lower(): p.id for p in Program.objects.all()}
    existing_codes = set(Subject.objects.values_list("code", flat=True))
    existing_names = {n.lower() for n in Subject.objects.values_list("name", flat=True)}

    preview: list[dict[str, object]] = []
    seen_codes: set[str] = set()
    seen_names: set[str] = set()

    for index, row in rows.fillna("").iterrows():
        values = {k: str(v).strip() for k, v in row.items()}
        record: dict[str, object] = {
            "row": index + 2,
            "subject_code": values.get("Subject Code", ""),
            "subject_name": values.get("Subject Name", ""),
            "semester": values.get("Semester", ""),
            "course": values.get("Course", ""),
            "department": values.get("Department", ""),
            "validation_status": "Valid",
            "error_message": "",
            "ready": True,
        }
        if not any(values.values()):
            record.update({"validation_status": "Error", "error_message": "Empty row", "ready": False})
            preview.append(record)
            continue

        errors: list[str] = []
        code = values.get("Subject Code", "")
        name = values.get("Subject Name", "")
        semester = values.get("Semester", "")
        course = values.get("Course", "")
        department = values.get("Department", "")
        credits = values.get("Credits", "")
        subject_type = values.get("Subject Type", "")
        status = values.get("Status", "")

        if not code:
            errors.append("Subject Code is required")
        elif not re.fullmatch(r"\d{12}", code):
            errors.append("Subject Code must be exactly 12 numeric digits")
        elif code in seen_codes or code in existing_codes:
            errors.append("Subject Code already exists")
        else:
            seen_codes.add(code)

        if not name:
            errors.append("Subject Name is required")
        elif len(name) > 200:
            errors.append("Subject Name exceeds 200 characters")
        elif name.lower() in seen_names or name.lower() in existing_names:
            errors.append("Subject Name already exists")
        else:
            seen_names.add(name.lower())

        try:
            sem_int = int(float(semester))
            if not 1 <= sem_int <= 10:
                errors.append("Semester must be between 1 and 10")
        except (ValueError, TypeError):
            errors.append("Semester must be an integer")

        if not course or course.lower() not in prog_lookup:
            errors.append(f"Programme/Course '{course}' does not exist")
        if not department or department.lower() not in dept_lookup:
            errors.append("Department does not exist")

        if credits not in {"", None}:
            try:
                cv = float(credits)
                if not 0 <= cv <= 20:
                    errors.append("Credits must be between 0 and 20")
            except ValueError:
                errors.append("Credits must be numeric")

        if subject_type not in {"Theory", "Practical", "Theory + Practical", "Project", "Internship", "Elective"}:
            errors.append("Invalid Subject Type")
        if status not in {"Active", "Inactive"}:
            errors.append("Invalid Status")

        if errors:
            record.update({"validation_status": "Error", "error_message": "; ".join(errors), "ready": False})
        preview.append(record)
    return preview


def import_subjects_from_dataframe(rows: pd.DataFrame, actor: User | int) -> dict[str, int]:
    actor_id = actor.id if hasattr(actor, "id") else actor
    preview = validate_subject_import(rows)
    summary = {"imported": 0, "updated": 0, "skipped": 0, "failed": 0}
    try:
        with transaction.atomic():
            for index, row in rows.fillna("").iterrows():
                if not preview[index].get("ready", False):
                    summary["skipped"] += 1
                    continue
                values = {k: str(v).strip() for k, v in row.items()}
                dept = Department.objects.filter(Q(name=values.get("Department", "")) | Q(code=values.get("Department", ""))).first()
                prog = Program.objects.filter(Q(code=values.get("Course", "")) | Q(name=values.get("Course", ""))).first()
                if not dept and prog and prog.department:
                    dept = prog.department
                if not dept:
                    summary["failed"] += 1
                    continue
                code = values.get("Subject Code", "")
                if Subject.objects.filter(code=code).exists():
                    summary["skipped"] += 1
                    continue
                Subject.objects.create(
                    code=code,
                    name=values.get("Subject Name", ""),
                    semester=int(float(values.get("Semester", "1"))),
                    department=dept,
                    program=prog,
                    credits=float(values.get("Credits", "0")) if values.get("Credits", "") else None,
                    subject_type=values.get("Subject Type", "Theory"),
                    status=values.get("Status", "Active"),
                )
                audit(actor_id, "BULK_IMPORT_SUBJECTS", "Subject", None, f"Imported {code}")
                summary["imported"] += 1
    except IntegrityError:
        summary["failed"] += 1
    return summary


def build_practical_import_template() -> bytes:
    template = pd.DataFrame([
        {
            "Subject Code": "CS301",
            "Practical Title": "Build a REST API",
            "Description": "Implement and document a small REST API.",
            "Learning Outcome": "Apply API design principles.",
            "Difficulty": "Medium",
            "Submission Date": "2026-12-31",
        }
    ])
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        template.to_excel(writer, index=False, sheet_name="Practicals")
    return buf.getvalue()


def validate_practical_import(rows: pd.DataFrame, faculty: User | int) -> list[dict[str, object]]:
    missing = [c for c in PRACTICAL_IMPORT_REQUIRED_COLUMNS if c not in rows.columns]
    if missing:
        raise ValueError(f"Missing columns: {', '.join(missing)}")

    assigned = faculty_subject_ids(faculty)
    subject_map = {s.code: s.id for s in Subject.objects.all()}
    subject_owner = {code: sid for code, sid in subject_map.items() if sid in assigned}
    existing_pairs = set(Practical.objects.values_list("subject_id", "title"))

    preview: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for index, row in rows.fillna("").iterrows():
        values = {k: str(v).strip() for k, v in row.items()}
        subject_code = values.get("Subject Code", "")
        title = values.get("Practical Title", "")
        difficulty = values.get("Difficulty", "Medium") or "Medium"
        sub_date_raw = values.get("Submission Date", "")

        record: dict[str, object] = {
            "row": index + 2,
            "subject_code": subject_code,
            "title": title,
            "difficulty": difficulty,
            "submission_date": sub_date_raw,
            "validation_status": "Valid",
            "error_message": "",
            "ready": True,
        }
        if not any(values.values()):
            record.update({"validation_status": "Error", "error_message": "Empty row", "ready": False})
            preview.append(record)
            continue

        errors: list[str] = []
        if not subject_code:
            errors.append("Subject Code is required")
        elif subject_code not in subject_map:
            errors.append("Subject does not exist in the system")
        elif subject_code not in subject_owner:
            errors.append(f"Subject '{subject_code}' is not assigned to you")

        if not title:
            errors.append("Practical Title is required")
        elif len(title) > 200:
            errors.append("Practical Title exceeds 200 characters")

        if difficulty and difficulty not in {"Easy", "Medium", "Hard"}:
            errors.append("Difficulty must be Easy, Medium, or Hard")

        if sub_date_raw:
            try:
                date.fromisoformat(sub_date_raw[:10])
            except ValueError:
                errors.append("Submission Date must be in YYYY-MM-DD format")

        if subject_code and title:
            key = (subject_code, title)
            if key in seen:
                errors.append("Duplicate practical in this sheet")
            else:
                seen.add(key)
            if subject_code in subject_owner and (subject_owner[subject_code], title) in existing_pairs:
                errors.append(f"Practical '{title}' already exists for subject '{subject_code}'")

        if errors:
            record.update({"validation_status": "Error", "error_message": "; ".join(errors), "ready": False})
        preview.append(record)
    return preview


@transaction.atomic
def import_practicals_from_dataframe(rows: pd.DataFrame, actor: User | int, faculty: User | int) -> dict[str, int]:
    actor_id = actor.id if hasattr(actor, "id") else actor
    preview = validate_practical_import(rows, faculty)
    summary = {"imported": 0, "failed": 0, "skipped": 0}
    subject_by_code = {s.code: s.id for s in Subject.objects.all()}
    next_num_tracker: dict[int, int] = {}

    for index, row in rows.fillna("").iterrows():
        if not preview[index].get("ready", False):
            summary["skipped"] += 1
            continue
        values = {k: str(v).strip() for k, v in row.items()}
        subject_code = values.get("Subject Code", "")
        subject_id = subject_by_code.get(subject_code)
        if subject_id is None:
            summary["failed"] += 1
            continue
        title = values.get("Practical Title", "")
        if Practical.objects.filter(subject_id=subject_id, title=title).exists():
            summary["skipped"] += 1
            continue

        difficulty = values.get("Difficulty", "") or "Medium"
        if difficulty not in {"Easy", "Medium", "Hard"}:
            difficulty = "Medium"
        sub_date = None
        sub_date_raw = values.get("Submission Date", "")
        if sub_date_raw:
            try:
                sub_date = date.fromisoformat(sub_date_raw[:10])
            except ValueError:
                sub_date = None

        if subject_id not in next_num_tracker:
            next_num_tracker[subject_id] = next_practical_number(subject_id)
        pnum = next_num_tracker[subject_id]
        next_num_tracker[subject_id] += 1

        p = Practical.objects.create(
            subject_id=subject_id,
            practical_number=pnum,
            title=title,
            description=values.get("Description", ""),
            learning_outcome=values.get("Learning Outcome", ""),
            difficulty=difficulty,
            max_marks=100,
            grade="A",
            submission_days=14,
            submission_date=sub_date,
            created_by_id=actor_id,
        )
        audit(actor_id, "BULK_IMPORT_PRACTICALS", "Practical", p.id, f"{subject_code}:{title}")
        summary["imported"] += 1
    return summary


@transaction.atomic
def unlock_user_account(user_id: int, actor: User | int | None = None) -> User:
    """Clear lockout flags and failed-attempt counters for a locked user account."""
    target = User.objects.select_related("role").filter(id=user_id).first()
    if not target:
        raise ValueError("User not found.")
    actor_id = actor.id if hasattr(actor, "id") else actor
    target.account_locked = False
    target.failed_attempts = 0
    target.save(update_fields=["account_locked", "failed_attempts"])
    audit(actor_id, "UNLOCK_ACCOUNT", "User", target.id, target.username)
    return target

