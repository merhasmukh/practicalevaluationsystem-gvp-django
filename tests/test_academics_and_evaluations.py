from datetime import date, datetime, timedelta
from unittest.mock import patch

import pandas as pd
import pytest
from django.urls import reverse

from apps.academics.models import Assignment, Department, Practical, Program, Subject
from apps.academics.services import (
    assign_faculty_subjects,
    assign_practical,
    create_practical,
    delete_practical,
    get_student_subject_progress,
    import_practicals_from_dataframe,
    update_practical,
)
from apps.accounts.models import Role, Student, User
from apps.accounts.services import hash_password
from apps.evaluations.ai_service import fetch_github_repository_code
from apps.evaluations.models import Submission
from apps.evaluations.services import delete_submission, grade_submission, save_submission


@pytest.fixture
def world(db):
    admin_role = Role.objects.create(name="Administrator")
    fac_role = Role.objects.create(name="Faculty")
    stu_role = Role.objects.create(name="Student")
    dept = Department.objects.create(code="CS", name="Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", total_semesters=4, department=dept)
    subj = Subject.objects.create(code="CS101", name="Python Lab", semester=1, department=dept, program=prog)
    other_subj = Subject.objects.create(code="CS102", name="Java Lab", semester=1, department=dept, program=prog)

    admin = User.objects.create(username="admin", full_name="Admin", email="a@x.org", password=hash_password("pass123"), role=admin_role)
    faculty = User.objects.create(username="faculty", full_name="Faculty", email="f@x.org", password=hash_password("pass123"), role=fac_role)
    u1 = User.objects.create(username="250160450001", full_name="Stu One", email="250160450001.gvp@gujaratvidyapith.org", password=hash_password("pass123"), role=stu_role)
    u2 = User.objects.create(username="250160450002", full_name="Stu Two", email="250160450002.gvp@gujaratvidyapith.org", password=hash_password("pass123"), role=stu_role)
    s1 = Student.objects.create(user=u1, enrollment_no="250160450001", semester=1, program="MCA", program_ref=prog)
    s2 = Student.objects.create(user=u2, enrollment_no="250160450002", semester=1, program="MCA", program_ref=prog)
    assign_faculty_subjects(faculty, [subj.id], admin)
    return {"admin": admin, "faculty": faculty, "subj": subj, "other_subj": other_subj, "s1": s1, "s2": s2}


def test_create_practical_requires_due_date(world):
    with pytest.raises(ValueError, match="due date is required"):
        create_practical(world["subj"].id, "Title", "desc", "A", None, world["faculty"])


def test_update_practical_all_fields_and_deadline_sync(world):
    past = date.today() - timedelta(days=3)
    future = date.today() + timedelta(days=10)
    p = create_practical(world["subj"].id, "P1", "d", "A", past, world["faculty"])
    assert assign_practical(p, world["faculty"]) == 2

    a1 = Assignment.objects.get(practical=p, student=world["s1"])
    a2 = Assignment.objects.get(practical=p, student=world["s2"])
    sub1 = save_submission(a1.id, "https://github.com/u/r1", world["s1"].user)
    assert sub1.is_late is True
    sub2 = save_submission(a2.id, "https://github.com/u/r2", world["s2"].user)
    grade_submission(sub2.id, world["faculty"], "B", "Good", "")

    updated = update_practical(
        p.id,
        world["faculty"],
        practical_number=2,
        title="Updated P1",
        max_marks=50,
        submission_date=future,
        unit_name="Unit-1",
    )
    assert updated.practical_number == 2
    assert updated.max_marks == 50
    assert updated.unit_name == "Unit-1"

    a1.refresh_from_db()
    sub1.refresh_from_db()
    a2.refresh_from_db()
    assert a1.deadline.date() == future
    assert sub1.is_late is False
    assert a1.status == "Submitted"
    assert a2.status == "Evaluated"


def test_student_delete_and_edit_ungraded_only(world):
    p = create_practical(world["subj"].id, "P1", "d", "A", date.today() + timedelta(days=5), world["faculty"])
    assign_practical(p, world["faculty"])
    a1 = Assignment.objects.get(practical=p, student=world["s1"])

    sub = save_submission(a1.id, "https://github.com/user/repo", world["s1"].user)
    with pytest.raises(ValueError, match="only delete your own"):
        delete_submission(a1.id, world["s2"].user)

    delete_submission(a1.id, world["s1"].user)
    a1.refresh_from_db()
    assert a1.status == "Assigned"
    assert Submission.objects.filter(id=sub.id).count() == 0

    sub2 = save_submission(a1.id, "https://github.com/user/repo/blob/main/App.py", world["s1"].user)
    grade_submission(sub2.id, world["faculty"], "A", "Great", "None")
    with pytest.raises(ValueError, match="already been graded"):
        delete_submission(a1.id, world["s1"].user)
    with pytest.raises(ValueError, match="already been graded"):
        save_submission(a1.id, "https://github.com/user/repo2", world["s1"].user)


def test_delete_practical_blocked_with_submissions(world):
    p = create_practical(world["subj"].id, "P1", "d", "A", date.today() + timedelta(days=5), world["faculty"])
    assign_practical(p, world["faculty"])
    a1 = Assignment.objects.get(practical=p, student=world["s1"])
    save_submission(a1.id, "https://github.com/user/repo", world["s1"].user)
    with pytest.raises(ValueError, match="submissions"):
        delete_practical(p.id, world["faculty"])


def test_bulk_practical_import_and_progress(world):
    df = pd.DataFrame([
        {"Subject Code": "CS101", "Practical Title": "Lab 1", "Difficulty": "Medium", "Submission Date": ""},
        {"Subject Code": "CS102", "Practical Title": "Not Assigned", "Difficulty": "Easy", "Submission Date": ""},
    ])
    summary = import_practicals_from_dataframe(df, world["faculty"], world["faculty"])
    assert summary["imported"] == 1 and summary["skipped"] == 1
    p = Practical.objects.get(subject=world["subj"], title="Lab 1")
    assign_practical(p, world["faculty"])
    rows = get_student_subject_progress(world["subj"].id)
    assert len(rows) == 2


def test_multifile_github_repo_scanner_mocked():
    class FakeResp:
        def __init__(self, status_code, json_data=None, text=""):
            self.status_code = status_code
            self._json = json_data
            self.text = text

        def json(self):
            return self._json

    def fake_get(url, **kwargs):
        if "api.github.com" in url:
            return FakeResp(200, {
                "tree": [
                    {"type": "blob", "path": "src/main.py"},
                    {"type": "blob", "path": "node_modules/pkg/index.js"},
                    {"type": "blob", "path": "README.md"},
                    {"type": "blob", "path": "src/utils.py"},
                ]
            })
        return FakeResp(200, text="print('hello')")

    with patch("apps.evaluations.ai_service.requests.get", side_effect=fake_get):
        code = fetch_github_repository_code("https://github.com/demo/project")
    assert "=== File: src/main.py ===" in code
    assert "=== File: src/utils.py ===" in code
    assert "node_modules" not in code


def test_http_views_student_and_faculty(client, world):
    client.force_login(world["faculty"])
    r_fac = client.get(reverse("academics:faculty_workspace"))
    assert r_fac.status_code == 200

    r_create = client.post(reverse("academics:faculty_create_practical"), {
        "subject_id": world["subj"].id,
        "title": "Web Practical",
        "difficulty": "Medium",
        "submission_date": (date.today() + timedelta(days=7)).isoformat(),
    })
    assert r_create.status_code == 302
    p = Practical.objects.get(title="Web Practical")
    assign_practical(p, world["faculty"])

    client.force_login(world["s1"].user)
    a1 = Assignment.objects.get(practical=p, student=world["s1"])
    r_sub = client.post(reverse("evaluations:student_submit", args=[a1.id]), {
        "github_url": "https://github.com/student/web-repo",
        "branch": "main",
        "documentation": "Done",
    })
    assert r_sub.status_code == 302
    a1.refresh_from_db()
    assert a1.status == "Submitted"


def test_admin_workspace_users_program_filter_and_tabs(client, world):
    client.force_login(world["admin"])
    prog = world["s1"].program_ref
    for url in [
        f"{reverse('academics:admin_workspace')}?tab=master&sub=programs",
        f"{reverse('academics:admin_workspace')}?tab=master&sub=departments",
        f"{reverse('academics:admin_workspace')}?tab=master&sub=subjects",
        f"{reverse('academics:admin_workspace')}?tab=faculty",
        f"{reverse('academics:admin_workspace')}?tab=users",
        f"{reverse('academics:admin_workspace')}?tab=users&program_id={prog.id}",
        f"{reverse('academics:admin_workspace')}?tab=import",
        f"{reverse('academics:admin_workspace')}?tab=reports",
        f"{reverse('academics:admin_workspace')}?tab=permissions",
    ]:
        resp = client.get(url)
        assert resp.status_code == 200
