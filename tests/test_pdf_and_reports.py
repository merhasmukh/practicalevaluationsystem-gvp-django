from datetime import date, datetime

import pytest
from django.urls import reverse

from apps.academics.models import Assignment, Department, Practical, Program, Subject
from apps.academics.services import assign_faculty_subjects
from apps.accounts.models import Role, Student, User
from apps.accounts.services import hash_password
from apps.evaluations.models import Evaluation, SubjectHeaderConfig, Submission
from apps.reports.pdf_service import (
    _build_activity_cell,
    _chunk_activity_flowables,
    generate_blank_master_pdf,
    generate_practical_list_pdf,
)


@pytest.mark.django_db
def test_pdf_master_student_and_no_same_page_split(client):
    fac_role = Role.objects.create(name="Faculty")
    stu_role = Role.objects.create(name="Student")
    dept = Department.objects.create(code="CS", name="Department of Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", department=dept)
    teacher = User.objects.create(username="hmer", full_name="Shri Hasmukh Mer", email="h@gvp.org", password=hash_password("p"), role=fac_role)
    stu_u = User.objects.create(username="250160450001", full_name="Student One", email="250160450001.gvp@gujaratvidyapith.org", password=hash_password("p"), role=stu_role)
    student = Student.objects.create(user=stu_u, enrollment_no="250160450001", semester=1, program="MCA", program_ref=prog)
    subj = Subject.objects.create(code="AI101", name="Python AI Lab", semester=1, department=dept, program=prog)
    assign_faculty_subjects(teacher, [subj.id], teacher)
    SubjectHeaderConfig.objects.create(subject=subj, subject_teacher="Shri Hasmukh Mer", subject_title="Python AI Lab")

    desc_45 = "Build a two-stage pipeline.\n" + "\n".join(
        f"- Step {i}: Perform evaluation check {i} for email quality." for i in range(1, 45)
    )
    p9 = Practical.objects.create(
        subject=subj,
        practical_number=9,
        practical_code="P9",
        title="Email Generator & Professionality Checker",
        description=desc_45,
        learning_outcome="LangChain Framework Understanding",
        submission_date=date(2026, 10, 14),
        created_by=teacher,
    )
    assert len(_chunk_activity_flowables(_build_activity_cell(p9), col_width=228.0)) == 1

    massive_desc = "\n".join(f"- Requirement {i}: Detailed validation step {i}." for i in range(1, 95))
    Practical.objects.create(
        subject=subj,
        practical_number=10,
        practical_code="P10",
        title="Massive Practical",
        description=massive_desc,
        submission_date=date(2026, 10, 20),
        created_by=teacher,
    )

    asgn = Assignment.objects.create(practical=p9, student=student, deadline=datetime(2026, 10, 14, 23, 59), status="Evaluated")
    sub = Submission.objects.create(assignment=asgn, github_url="https://github.com/stu/repo")
    Evaluation.objects.create(submission=sub, evaluator=teacher, grade="A", remarks="Good work", published=True)

    master_bytes = generate_blank_master_pdf(subj.id).getvalue()
    assert master_bytes.startswith(b"%PDF-")

    student_bytes = generate_practical_list_pdf(subj.id, student.id).getvalue()
    assert student_bytes.startswith(b"%PDF-")

    client.force_login(stu_u)
    resp = client.get(reverse("reports:student_pdf", args=[subj.id, student.id]))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"
