"""Idempotent data migration command from legacy Streamlit SQLite (tpems.db) to Django."""
from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.academics.models import Assignment, Department, FacultySubject, Practical, Program, Subject
from apps.accounts.models import LoginLog, Permission, Role, RolePermission, Student, User
from apps.core.models import AuditLog
from apps.evaluations.models import Evaluation, SubjectHeaderConfig, Submission


def _parse_dt(val):
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val
    return datetime.fromisoformat(str(val).replace("Z", "+00:00")).replace(tzinfo=None)


def _parse_date(val):
    if val is None or val == "":
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    return date.fromisoformat(str(val)[:10])


class Command(BaseCommand):
    help = "Import existing data from legacy Streamlit tpems.db SQLite database into Django."

    def add_arguments(self, parser):
        parser.add_argument("--sqlite-path", required=True, help="Path to legacy tpems.db file")
        parser.add_argument("--assets-dir", default="", help="Optional legacy assets directory to copy signature images")

    def _copy_sig(self, rel_path: str | None, assets_dir: str) -> str:
        if not rel_path:
            return ""
        src = Path(rel_path)
        if not src.is_absolute() and assets_dir:
            base = Path(assets_dir).parent if Path(assets_dir).name == "assets" else Path(assets_dir)
            src = base / rel_path
        if src.is_file():
            dest_dir = Path(settings.MEDIA_ROOT) / "signatures"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            shutil.copy2(src, dest)
            return f"signatures/{src.name}"
        return ""

    @transaction.atomic
    def handle(self, *args, **options):
        sqlite_path = Path(options["sqlite_path"])
        if not sqlite_path.is_file():
            raise CommandError(f"SQLite file not found: {sqlite_path}")
        assets_dir = options.get("assets_dir") or str(sqlite_path.parent)

        conn = sqlite3.connect(str(sqlite_path))
        conn.row_factory = sqlite3.Row

        def rows(table: str):
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            return conn.execute(f"SELECT * FROM {table}").fetchall() if exists else []

        role_map: dict[int, Role] = {}
        for r in rows("roles"):
            obj, _ = Role.objects.get_or_create(name=r["name"])
            role_map[r["id"]] = obj

        perm_map: dict[int, Permission] = {}
        for p in rows("permissions"):
            obj, _ = Permission.objects.get_or_create(code=p["code"], defaults={"description": p["description"] or ""})
            perm_map[p["id"]] = obj

        for rp in rows("role_permissions"):
            if rp["role_id"] in role_map and rp["permission_id"] in perm_map:
                RolePermission.objects.get_or_create(role=role_map[rp["role_id"]], permission=perm_map[rp["permission_id"]])

        dept_map: dict[int, Department] = {}
        for d in rows("departments"):
            obj, _ = Department.objects.get_or_create(code=d["code"], defaults={"name": d["name"]})
            dept_map[d["id"]] = obj

        prog_map: dict[int, Program] = {}
        for p in rows("programs"):
            obj, _ = Program.objects.get_or_create(
                code=p["code"],
                defaults={
                    "name": p["name"],
                    "duration_months": p["duration_months"] or 24,
                    "total_semesters": p["total_semesters"] or 4,
                    "department": dept_map.get(p["department_id"]),
                },
            )
            prog_map[p["id"]] = obj

        user_map: dict[int, User] = {}
        for u in rows("users"):
            role = role_map.get(u["role_id"])
            sig_rel = self._copy_sig(u["signature_image_path"] if "signature_image_path" in u.keys() else None, assets_dir)
            obj, created = User.objects.get_or_create(
                username=u["username"],
                defaults={
                    "full_name": u["full_name"],
                    "email": u["email"],
                    "password": u["password_hash"],
                    "role": role,
                    "is_active": bool(u["is_active"]),
                    "is_staff": bool(role and role.name == "Administrator"),
                    "failed_attempts": u["failed_attempts"] or 0,
                    "account_locked": bool(u["account_locked"]),
                    "last_login": _parse_dt(u["last_login"]),
                    "signature_image": sig_rel or None,
                },
            )
            user_map[u["id"]] = obj

        student_map: dict[int, Student] = {}
        for s in rows("students"):
            if s["user_id"] not in user_map:
                continue
            obj, _ = Student.objects.get_or_create(
                enrollment_no=s["enrollment_no"],
                defaults={
                    "user": user_map[s["user_id"]],
                    "semester": s["semester"],
                    "program": s["program"] or "MCA",
                    "program_ref": prog_map.get(s["program_id"]),
                },
            )
            student_map[s["id"]] = obj

        subj_map: dict[int, Subject] = {}
        for s in rows("subjects"):
            dept = dept_map.get(s["department_id"])
            if not dept:
                continue
            obj, _ = Subject.objects.get_or_create(
                code=s["code"],
                defaults={
                    "name": s["name"],
                    "semester": s["semester"],
                    "department": dept,
                    "program": prog_map.get(s["program_id"]),
                },
            )
            subj_map[s["id"]] = obj

        for fs in rows("faculty_subjects"):
            if fs["faculty_id"] in user_map and fs["subject_id"] in subj_map:
                FacultySubject.objects.get_or_create(
                    faculty=user_map[fs["faculty_id"]],
                    subject=subj_map[fs["subject_id"]],
                    defaults={
                        "assigned_at": _parse_dt(fs["assigned_at"]) or datetime.utcnow(),
                        "assigned_by": user_map.get(fs["assigned_by"]),
                    },
                )

        prac_map: dict[int, Practical] = {}
        for p in rows("practicals"):
            if p["subject_id"] not in subj_map or p["created_by"] not in user_map:
                continue
            obj, _ = Practical.objects.get_or_create(
                subject=subj_map[p["subject_id"]],
                practical_number=p["practical_number"],
                defaults={
                    "title": p["title"],
                    "description": p["description"] or "",
                    "learning_outcome": p["learning_outcome"] or "",
                    "difficulty": p["difficulty"] or "Medium",
                    "max_marks": p["max_marks"] or 100,
                    "grade": p["grade"] or "A",
                    "submission_days": p["submission_days"] or 7,
                    "submission_date": _parse_date(p["submission_date"]),
                    "unit_name": p["unit_name"],
                    "practical_code": p["practical_code"],
                    "assigned_date": _parse_date(p["assigned_date"]),
                    "created_by": user_map[p["created_by"]],
                },
            )
            prac_map[p["id"]] = obj

        asgn_map: dict[int, Assignment] = {}
        for a in rows("assignments"):
            if a["practical_id"] not in prac_map or a["student_id"] not in student_map:
                continue
            obj, _ = Assignment.objects.get_or_create(
                practical=prac_map[a["practical_id"]],
                student=student_map[a["student_id"]],
                defaults={
                    "assigned_at": _parse_dt(a["assigned_at"]) or datetime.utcnow(),
                    "deadline": _parse_dt(a["deadline"]) or datetime.utcnow(),
                    "status": a["status"] or "Assigned",
                },
            )
            asgn_map[a["id"]] = obj

        sub_map: dict[int, Submission] = {}
        for sub in rows("submissions"):
            if sub["assignment_id"] not in asgn_map:
                continue
            obj, _ = Submission.objects.get_or_create(
                assignment=asgn_map[sub["assignment_id"]],
                defaults={
                    "github_url": sub["github_url"],
                    "commit_hash": sub["commit_hash"] or "",
                    "branch": sub["branch"] or "main",
                    "documentation": sub["documentation"] or "",
                    "remarks": sub["remarks"] or "",
                    "submitted_at": _parse_dt(sub["submitted_at"]) or datetime.utcnow(),
                    "is_late": bool(sub["is_late"]),
                },
            )
            sub_map[sub["id"]] = obj

        for ev in rows("evaluations"):
            if ev["submission_id"] not in sub_map or ev["evaluator_id"] not in user_map:
                continue
            Evaluation.objects.get_or_create(
                submission=sub_map[ev["submission_id"]],
                defaults={
                    "evaluator": user_map[ev["evaluator_id"]],
                    "code_quality": ev["code_quality"] or 0,
                    "logic": ev["logic"] or 0,
                    "output": ev["output"] or 0,
                    "documentation": ev["documentation"] or 0,
                    "git_usage": ev["git_usage"] or 0,
                    "innovation": ev["innovation"] or 0,
                    "total_marks": ev["total_marks"] or 0,
                    "grade": ev["grade"] or "F",
                    "remarks": ev["remarks"] or "",
                    "suggestions": ev["suggestions"] or "",
                    "published": bool(ev["published"]),
                    "evaluated_at": _parse_dt(ev["evaluated_at"]) or datetime.utcnow(),
                },
            )

        for cfg in rows("subject_header_configs"):
            if cfg["subject_id"] not in subj_map:
                continue
            sig_rel = self._copy_sig(cfg["signature_image_path"], assets_dir)
            SubjectHeaderConfig.objects.get_or_create(
                subject=subj_map[cfg["subject_id"]],
                defaults={
                    "institution_name": cfg["institution_name"] or "Gujarat Vidyapith",
                    "department_name": cfg["department_name"] or "Department of Computer Science",
                    "course_name": cfg["course_name"] or "",
                    "academic_year": cfg["academic_year"] or "2026-27",
                    "subject_teacher": cfg["subject_teacher"] or "",
                    "subject_title": cfg["subject_title"] or "",
                    "signature_image": sig_rel or None,
                },
            )

        conn.close()
        self.stdout.write(
            self.style.SUCCESS(
                f"Legacy import complete: {len(user_map)} users, {len(student_map)} students, "
                f"{len(subj_map)} subjects, {len(prac_map)} practicals, {len(sub_map)} submissions."
            )
        )
