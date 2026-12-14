import pytest
from django.test import override_settings
from django.urls import reverse

from apps.academics.models import Department, Program
from apps.accounts.models import Role, Student, User
from apps.accounts.services import (
    MAX_FAILED_ATTEMPTS,
    authenticate_google_user,
    authenticate_user_credentials,
    consume_password_reset,
    create_password_reset,
    hash_password,
    parse_enrollment_from_email,
    register_google_faculty,
    register_google_student,
    register_student,
    verify_password,
    verify_password_reset,
)


@pytest.mark.django_db
def test_password_hash_and_lockout():
    role = Role.objects.create(name="Faculty")
    user = User.objects.create(
        username="fac1",
        full_name="Faculty One",
        email="fac1@gujaratvidyapith.org",
        password=hash_password("Secret123"),
        role=role,
    )
    assert verify_password("Secret123", user.password)
    assert authenticate_user_credentials("fac1", "Secret123") == user

    for _ in range(MAX_FAILED_ATTEMPTS):
        assert authenticate_user_credentials("fac1", "wrong") is None

    user.refresh_from_db()
    assert user.account_locked is True
    assert authenticate_user_credentials("fac1", "Secret123") is None


@pytest.mark.django_db
def test_password_reset_roundtrip():
    role = Role.objects.create(name="Student")
    user = User.objects.create(
        username="250160450001",
        full_name="Stu",
        email="250160450001.gvp@gujaratvidyapith.org",
        password=hash_password("oldpass123"),
        role=role,
    )
    _, token = create_password_reset(user)
    assert verify_password_reset(token) == user
    ok, _ = consume_password_reset(token, "newpass123")
    assert ok is True
    assert verify_password_reset(token) is None
    user.refresh_from_db()
    assert verify_password("newpass123", user.password)


@pytest.mark.django_db
def test_student_self_registration_and_validation():
    dept = Department.objects.create(code="CS", name="Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", total_semesters=4, department=dept)

    assert parse_enrollment_from_email("250160450310.gvp@gujaratvidyapith.org") == "250160450310"
    assert parse_enrollment_from_email("210160450@gujaratvidyapith.org") == "210160450"

    user, err = register_student("bad@gmail.com", "secret12", "secret12", "Name", prog.id, 1)
    assert user is None and "gujaratvidyapith.org" in err

    user, err = register_student("250160450310.gvp@gujaratvidyapith.org", "secret12", "secret12", "Rohan", prog.id, 2)
    assert err is None
    assert user.student.enrollment_no == "250160450310"
    assert user.student.semester == 2


@pytest.mark.django_db
@override_settings(TPEMS_ADMIN_EMAILS=("admin@gujaratvidyapith.org",), GOOGLE_HOSTED_DOMAIN="gujaratvidyapith.org")
def test_google_oauth_flows():
    dept = Department.objects.create(code="CS", name="Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", total_semesters=4, department=dept)

    admin_user, err = authenticate_google_user({"email": "admin@gujaratvidyapith.org", "name": "Chief Admin"})
    assert err is None and admin_user.role.name == "Administrator"

    _, err_stu = authenticate_google_user({"email": "250160450999.gvp@gujaratvidyapith.org", "name": "Stu"})
    assert err_stu == "FIRST_TIME_STUDENT_SETUP"

    stu_user, err_reg = register_google_student(
        {"email": "250160450999.gvp@gujaratvidyapith.org", "name": "Stu"}, prog.id, 1
    )
    assert err_reg is None and Student.objects.filter(user=stu_user).exists()

    _, err_fac = authenticate_google_user({"email": "prof@gujaratvidyapith.org", "name": "Prof"})
    assert err_fac == "FIRST_TIME_FACULTY_SETUP"
    fac_user, err_fac_reg = register_google_faculty({"email": "prof@gujaratvidyapith.org", "name": "Prof"})
    assert err_fac_reg is None and fac_user.role.name == "Faculty"


@pytest.mark.django_db
def test_login_page_and_view_switcher(client):
    Role.objects.create(name="Administrator")
    admin_role = Role.objects.get(name="Administrator")
    User.objects.create(
        username="admin",
        full_name="Admin",
        email="admin@example.com",
        password=hash_password("adminpass"),
        role=admin_role,
        is_staff=True,
    )
    resp = client.post(reverse("accounts:login"), {"username": "admin", "password": "adminpass"})
    assert resp.status_code == 302

    resp_switch = client.post(reverse("accounts:switch_view"), {"active_view": "Faculty"})
    assert resp_switch.status_code == 302
    assert client.session["active_view"] == "Faculty"
