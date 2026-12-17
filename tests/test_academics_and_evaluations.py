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

    class OkResp:
        status_code = 200
        url = "https://github.com/student/web-repo"
        def close(self):
            pass

    with patch("apps.evaluations.services.requests.head", return_value=OkResp()):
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


def test_deactivated_student_hidden_system_wide_and_reactivated(client, world):
    from apps.reports.views import marks_queryset

    p = create_practical(world["subj"].id, "Active Filter Test", "d", "A", date.today() + timedelta(days=5), world["faculty"])
    assign_practical(p, world["faculty"])
    a1 = Assignment.objects.get(practical=p, student=world["s1"])
    a2 = Assignment.objects.get(practical=p, student=world["s2"])
    save_submission(a1.id, "https://github.com/u/s1", world["s1"].user)
    save_submission(a2.id, "https://github.com/u/s2", world["s2"].user)

    # Admin deactivates student 2
    client.force_login(world["admin"])
    resp_deact = client.post(
        reverse("academics:admin_toggle_user_active", args=[world["s2"].user.id]),
        {"is_active": "0", "status": "active"},
    )
    assert resp_deact.status_code == 302
    world["s2"].user.refresh_from_db()
    assert world["s2"].user.is_active is False

    # Student 2 is hidden from active roster & all_users (active filter), visible under deactivated filter
    resp_active = client.get(f"{reverse('academics:admin_workspace')}?tab=users&status=active")
    assert [s.enrollment_no for s in resp_active.context["students"]] == [world["s1"].enrollment_no]
    assert world["s2"].user.username not in [u.username for u in resp_active.context["all_users"]]

    resp_active_clean = client.get(f"{reverse('academics:admin_workspace')}?tab=users&status=active")
    assert world["s1"].enrollment_no.encode() in resp_active_clean.content
    assert world["s2"].enrollment_no.encode() not in resp_active_clean.content

    resp_inactive = client.get(f"{reverse('academics:admin_workspace')}?tab=users&status=inactive")
    assert [s.enrollment_no for s in resp_inactive.context["students"]] == [world["s2"].enrollment_no]
    assert [u.username for u in resp_inactive.context["all_users"]] == [world["s2"].user.username]
    assert [s.enrollment_no for s in resp_inactive.context["promo_students"]] == [world["s1"].enrollment_no]

    # Hidden from progress, faculty queue, marks report, dashboard, and new practical assignments
    progress = get_student_subject_progress(world["subj"].id)
    assert [r["enrollment_no"] for r in progress] == [world["s1"].enrollment_no]

    from apps.evaluations.services import submissions_for_faculty
    fac_subs = submissions_for_faculty(world["faculty"])
    assert [s.assignment.student_id for s in fac_subs] == [world["s1"].id]
    assert list(marks_queryset().values_list("student_id", flat=True)) == [world["s1"].id]

    p2 = create_practical(world["subj"].id, "After Deactivate", "d", "A", date.today() + timedelta(days=6), world["faculty"])
    assert assign_practical(p2, world["faculty"]) == 1
    assert Assignment.objects.filter(practical=p2, student=world["s2"]).exists() is False

    # Admin re-activates student 2 -> data returns
    client.post(
        reverse("academics:admin_toggle_user_active", args=[world["s2"].user.id]),
        {"is_active": "1", "status": "inactive"},
    )
    assert [r["enrollment_no"] for r in get_student_subject_progress(world["subj"].id)] == [
        world["s1"].enrollment_no,
        world["s2"].enrollment_no,
    ]


def test_bulk_toggle_and_semester_promotion(client, world):
    client.force_login(world["admin"])
    prog = world["s1"].program_ref

    # Bulk deactivate both students via HTTP
    resp_deact = client.post(
        reverse("academics:admin_bulk_toggle_students_active"),
        {"bulk_action": "deactivate", "user_ids": [world["s1"].user.id, world["s2"].user.id], "status": "active"},
    )
    assert resp_deact.status_code == 302
    world["s1"].user.refresh_from_db()
    world["s2"].user.refresh_from_db()
    assert world["s1"].user.is_active is False and world["s2"].user.is_active is False

    # Bulk activate both students via HTTP
    resp_act = client.post(
        reverse("academics:admin_bulk_toggle_students_active"),
        {"bulk_action": "activate", "user_ids": [world["s1"].user.id, world["s2"].user.id], "status": "inactive"},
    )
    assert resp_act.status_code == 302
    world["s1"].user.refresh_from_db()
    world["s2"].user.refresh_from_db()
    assert world["s1"].user.is_active is True and world["s2"].user.is_active is True

    # Promote only s1 from Sem 1 -> Sem 2 (s2 detained in Sem 1)
    resp_promo = client.post(
        reverse("academics:admin_promote_students"),
        {"promo_program_id": prog.id, "promo_semester": 1, "student_ids": [world["s1"].id]},
    )
    assert resp_promo.status_code == 302
    world["s1"].refresh_from_db()
    world["s2"].refresh_from_db()
    assert world["s1"].semester == 2
    assert world["s2"].semester == 1

    # Final semester graduation deactivates s1 when in Sem 4
    world["s1"].semester = prog.total_semesters
    world["s1"].save()
    resp_grad = client.post(
        reverse("academics:admin_promote_students"),
        {"promo_program_id": prog.id, "promo_semester": prog.total_semesters, "student_ids": [world["s1"].id]},
    )
    assert resp_grad.status_code == 302
    world["s1"].user.refresh_from_db()
    world["s1"].refresh_from_db()
    assert world["s1"].user.is_active is False
    assert world["s1"].semester == prog.total_semesters


def test_github_url_reachability_and_duplicate_detection(client, world):
    import requests as req_lib
    from apps.evaluations.services import duplicate_submissions_map

    p = create_practical(world["subj"].id, "Integrity Lab", "d", "A", date.today() + timedelta(days=5), world["faculty"])
    p_other = create_practical(world["subj"].id, "Other Lab", "d", "A", date.today() + timedelta(days=5), world["faculty"])
    assign_practical(p, world["faculty"])
    assign_practical(p_other, world["faculty"])

    a1 = Assignment.objects.get(practical=p, student=world["s1"])
    a2 = Assignment.objects.get(practical=p, student=world["s2"])
    a1_other = Assignment.objects.get(practical=p_other, student=world["s1"])

    class FakeResp:
        def __init__(self, status_code, url="https://github.com/student/shared-repo"):
            self.status_code = status_code
            self.url = url
        def close(self):
            pass

    # 404 rejected
    with patch("apps.evaluations.services.requests.head", return_value=FakeResp(404)):
        with pytest.raises(ValueError, match="HTTP 404"):
            save_submission(a1.id, "https://github.com/student/missing-repo", world["s1"].user, verify_reachable=True)

    # 403 / private rejected
    with patch("apps.evaluations.services.requests.head", return_value=FakeResp(403)):
        with pytest.raises(ValueError, match="private"):
            save_submission(a1.id, "https://github.com/student/private-repo", world["s1"].user, verify_reachable=True)

    # Network timeout allowed with warning
    with patch("apps.evaluations.services.requests.head", side_effect=req_lib.Timeout("timed out")):
        sub_timeout = save_submission(a1.id, "https://github.com/Student/Shared-Repo/", world["s1"].user, verify_reachable=True)
    assert getattr(sub_timeout, "_reachability_warning", None) is not None

    # HTTP 200 via student HTTP endpoint
    client.force_login(world["s2"].user)
    with patch("apps.evaluations.services.requests.head", return_value=FakeResp(200)):
        resp_sub = client.post(reverse("evaluations:student_submit", args=[a2.id]), {
            "github_url": "https://github.com/student/shared-repo",
            "branch": "main",
        })
    assert resp_sub.status_code == 302
    sub2 = Submission.objects.get(assignment=a2)

    # Same URL in a different practical should NOT trigger duplicate with p
    sub_other_p = save_submission(a1_other.id, "https://github.com/student/shared-repo", world["s1"].user)

    dup_map = duplicate_submissions_map([p.id, p_other.id])
    assert sub_timeout.id in dup_map and sub2.id in dup_map
    assert sub_other_p.id not in dup_map
    assert dup_map[sub_timeout.id][0]["enrollment_no"] == world["s2"].enrollment_no

    # Faculty Evaluate page shows warning banner
    client.force_login(world["faculty"])
    resp_eval = client.get(f"{reverse('academics:faculty_workspace')}?tab=evaluate&submission_id={sub_timeout.id}")
    assert resp_eval.status_code == 200
    assert b"Duplicate GitHub URL Detected" in resp_eval.content
    assert world["s2"].enrollment_no.encode() in resp_eval.content


def test_admin_security_audit_and_unlock(client, world):
    from apps.academics.services import unlock_user_account
    from apps.accounts.models import LoginLog
    from apps.core.models import AuditLog, audit

    # Lock student 1 account and seed audit & login logs
    s1_user = world["s1"].user
    s1_user.account_locked = True
    s1_user.failed_attempts = 5
    s1_user.save(update_fields=["account_locked", "failed_attempts"])

    audit(world["faculty"], "CREATE_PRACTICAL", "Practical", 99, "Created test practical")
    audit(world["admin"], "UPDATE_USER", "User", s1_user.id, "Updated student profile")
    LoginLog.objects.create(user=s1_user, username=s1_user.username, role="Student", status="failed:wrong-password", ip_address="10.0.0.5", browser="Chrome", os="macOS")
    LoginLog.objects.create(user=world["admin"], username=world["admin"].username, role="Administrator", status="success", ip_address="10.0.0.1", browser="Chrome", os="macOS")

    client.force_login(world["admin"])

    # Security tab renders locked account, audit logs, and login history
    resp = client.get(f"{reverse('academics:admin_workspace')}?tab=security")
    assert resp.status_code == 200
    assert [u.username for u in resp.context["locked_users"]] == [s1_user.username]
    assert b"CREATE_PRACTICAL" in resp.content
    assert b"failed:wrong-password" in resp.content

    # Filters narrow audit and login logs cleanly
    resp_filtered = client.get(
        f"{reverse('academics:admin_workspace')}?tab=security&audit_action=CREATE_PRACTICAL&login_status=failed:wrong-password"
    )
    assert resp_filtered.status_code == 200
    assert [log.action for log in resp_filtered.context["audit_page_obj"]] == ["CREATE_PRACTICAL"]
    assert [log.username for log in resp_filtered.context["login_page_obj"]] == [s1_user.username]

    # CSV exports respect filters and return text/csv
    csv_audit = client.get(f"{reverse('academics:admin_export_audit_logs_csv')}?audit_action=CREATE_PRACTICAL")
    assert csv_audit.status_code == 200
    assert "text/csv" in csv_audit["Content-Type"]
    audit_text = csv_audit.content.decode()
    assert "CREATE_PRACTICAL" in audit_text
    assert "UPDATE_USER" not in audit_text

    csv_login = client.get(f"{reverse('academics:admin_export_login_logs_csv')}?login_status=success")
    assert csv_login.status_code == 200
    assert "text/csv" in csv_login["Content-Type"]
    login_text = csv_login.content.decode()
    assert world["admin"].username in login_text
    assert "failed:wrong-password" not in login_text

    # One-click POST unlock clears flags and writes UNLOCK_ACCOUNT audit
    resp_unlock = client.post(reverse("academics:admin_unlock_user_account", args=[s1_user.id]))
    assert resp_unlock.status_code == 302
    assert "tab=security" in resp_unlock.url
    s1_user.refresh_from_db()
    assert s1_user.account_locked is False
    assert s1_user.failed_attempts == 0
    assert AuditLog.objects.filter(action="UNLOCK_ACCOUNT", entity="User", entity_id=s1_user.id).exists()

    # Service-level missing user raises cleanly
    with pytest.raises(ValueError, match="User not found"):
        unlock_user_account(999999, world["admin"])


def test_external_examiner_readonly_viva_and_write_guards(client, world):
    from apps.accounts.services import ensure_role

    ext_role = ensure_role("External Examiner")
    ext = User.objects.create(
        username="ext1",
        full_name="Dr. External Examiner",
        email="ext1@example.com",
        password=hash_password("extpass12"),
        role=ext_role,
    )

    # Create practical in subj & other_subj, assign, submit & grade in subj
    p1 = create_practical(world["subj"].id, "LangChain Viva Lab", "Build a chain", "A", date.today() + timedelta(days=5), world["faculty"])
    p2 = create_practical(world["other_subj"].id, "Java Streams", "Streams lab", "A", date.today() + timedelta(days=5), world["admin"])
    assign_practical(p1, world["faculty"])
    assign_practical(p2, world["admin"])
    a1 = Assignment.objects.get(practical=p1, student=world["s1"])
    a2 = Assignment.objects.get(practical=p2, student=world["s1"])
    sub1 = save_submission(a1.id, "https://github.com/u/viva-repo", world["s1"].user)
    save_submission(a2.id, "https://github.com/u/java-repo", world["s1"].user)
    grade_submission(sub1.id, world["faculty"], "A", "Clean architecture", "Add tests")

    client.force_login(ext)

    # Visiting faculty workspace redirects to examiner workspace
    resp_fac = client.get(reverse("academics:faculty_workspace"))
    assert resp_fac.status_code == 302 and reverse("academics:examiner_workspace") in resp_fac.url

    # Unassigned examiner gets read-only view across all subjects + marks tab
    resp_viva = client.get(reverse("academics:examiner_workspace"))
    assert resp_viva.status_code == 200
    assert resp_viva.context["is_assigned_scoped"] is False
    assert {s.id for s in resp_viva.context["subjects"]} == {world["subj"].id, world["other_subj"].id}
    assert b"LangChain Viva Lab" in resp_viva.content
    assert b"Clean architecture" in resp_viva.content

    resp_marks = client.get(f"{reverse('academics:examiner_workspace')}?tab=marks&subject_id={world['subj'].id}")
    assert resp_marks.status_code == 200
    assert world["s1"].enrollment_no.encode() in resp_marks.content

    # Read-only AI viva question generation works for External Examiner
    with (
        patch("apps.evaluations.views.fetch_github_repository_code", return_value="print('hello')"),
        patch("apps.evaluations.views.analyze_code_with_sarvam", return_value={
            "remarks": "Well structured",
            "suggestions": "Handle edge cases",
            "viva_questions": ["How does LCEL compose chains?"],
        }),
    ):
        resp_ai = client.post(reverse("evaluations:faculty_ai_analyze", args=[sub1.id]))
    assert resp_ai.status_code == 200
    assert b"How does LCEL compose chains?" in resp_ai.content

    # Assigning subj scopes External Examiner strictly to subj
    assign_faculty_subjects(ext, [world["subj"].id], world["admin"])
    resp_scoped = client.get(reverse("academics:examiner_workspace"))
    assert resp_scoped.status_code == 200
    assert resp_scoped.context["is_assigned_scoped"] is True
    assert [s.id for s in resp_scoped.context["subjects"]] == [world["subj"].id]

    # All practical/evaluation/PDF write actions return 403 Forbidden
    assert client.post(reverse("academics:faculty_create_practical"), {"subject_id": world["subj"].id, "title": "Hack"}).status_code == 403
    assert client.post(reverse("academics:faculty_update_practical", args=[p1.id]), {"title": "Hack"}).status_code == 403
    assert client.post(reverse("academics:faculty_delete_practical", args=[p1.id])).status_code == 403
    assert client.post(reverse("academics:faculty_assign_practical"), {"practical_id": p1.id}).status_code == 403
    assert client.post(reverse("evaluations:faculty_grade", args=[sub1.id]), {"grade": "F"}).status_code == 403
    assert client.post(reverse("evaluations:faculty_pdf_header", args=[world["subj"].id]), {"institution_name": "X"}).status_code == 403
    assert client.post(reverse("evaluations:faculty_signature", args=[world["subj"].id]), {"action": "remove"}).status_code == 403


