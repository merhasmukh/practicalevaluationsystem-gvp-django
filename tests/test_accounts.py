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


@pytest.mark.django_db
def test_deactivated_student_blocked_everywhere_and_active_session_invalidated(client):
    dept = Department.objects.create(code="CS", name="Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", total_semesters=4, department=dept)
    user, err = register_student("250160450777.gvp@gujaratvidyapith.org", "secret12", "secret12", "Left Stu", prog.id, 1)
    assert err is None

    # Create password reset token before deactivation
    _, reset_token = create_password_reset(user)

    # Log in while active
    assert client.post(reverse("accounts:login"), {"username": user.username, "password": "secret12"}).status_code == 302
    assert client.get(reverse("dashboard:home")).status_code == 200

    # Deactivate account
    user.is_active = False
    user.save(update_fields=["is_active"])

    # Active session is immediately terminated on next request
    resp = client.get(reverse("dashboard:home"))
    assert resp.status_code == 302 and reverse("accounts:login") in resp.url

    # Local login, password reset, self-registration, and Google onboarding all blocked
    assert authenticate_user_credentials(user.username, "secret12") is None
    assert verify_password_reset(reset_token) is None
    assert consume_password_reset(reset_token, "newpass12")[0] is False

    reg_u, reg_err = register_student("250160450777.gvp@gujaratvidyapith.org", "secret12", "secret12", "Left Stu", prog.id, 1)
    assert reg_u is None and "deactivated" in reg_err.lower()

    g_u, g_err = register_google_student({"email": "250160450777.gvp@gujaratvidyapith.org", "name": "Left Stu"}, prog.id, 1)
    assert g_u is None and "deactivated" in g_err.lower()


@pytest.mark.django_db
def test_profile_change_password_and_faculty_signature(client, tmp_path, settings):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from apps.core.models import AuditLog

    settings.MEDIA_ROOT = str(tmp_path)
    dept = Department.objects.create(code="CS", name="Computer Science")
    prog = Program.objects.create(code="MCA", name="MCA", total_semesters=4, department=dept)
    stu, _ = register_student("250160450888.gvp@gujaratvidyapith.org", "oldpass12", "oldpass12", "Profile Stu", prog.id, 1)

    client.force_login(stu)
    assert client.get(reverse("accounts:profile")).status_code == 200

    # Wrong current password rejected
    client.post(reverse("accounts:profile"), {
        "action": "change_password",
        "current_password": "wrong",
        "new_password": "newpass123",
        "confirm_password": "newpass123",
    })
    stu.refresh_from_db()
    assert authenticate_user_credentials(stu.username, "oldpass12") is not None

    # Valid change updates hash, writes audit, keeps session alive
    resp_ok = client.post(reverse("accounts:profile"), {
        "action": "change_password",
        "current_password": "oldpass12",
        "new_password": "newpass123",
        "confirm_password": "newpass123",
    })
    assert resp_ok.status_code == 302
    assert authenticate_user_credentials(stu.username, "newpass123") is not None
    assert authenticate_user_credentials(stu.username, "oldpass12") is None
    assert AuditLog.objects.filter(actor=stu, action="CHANGE_PASSWORD", entity="User", entity_id=stu.id).exists()
    assert client.get(reverse("accounts:profile")).status_code == 200

    # Students cannot upload a faculty digital signature
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    client.post(reverse("accounts:profile"), {
        "action": "upload_signature",
        "signature_image": SimpleUploadedFile("sig.png", png_bytes, content_type="image/png"),
    })
    stu.refresh_from_db()
    assert not stu.signature_image

    # Faculty & External Examiner can upload and remove their profile digital signature
    from apps.accounts.services import ensure_role

    ext_role = ensure_role("External Examiner")
    ext_user = User.objects.create(
        username="ext_sig",
        full_name="External Examiner",
        email="extsig@example.com",
        password=hash_password("extpass12"),
        role=ext_role,
    )
    client.force_login(ext_user)
    resp_sig = client.post(reverse("accounts:profile"), {
        "action": "upload_signature",
        "signature_image": SimpleUploadedFile("examiner_sig.png", png_bytes, content_type="image/png"),
    })
    assert resp_sig.status_code == 302
    ext_user.refresh_from_db()
    assert bool(ext_user.signature_image)
    assert AuditLog.objects.filter(actor=ext_user, action="UPDATE_SIGNATURE").exists()

    client.post(reverse("accounts:profile"), {"action": "remove_signature"})
    ext_user.refresh_from_db()
    assert not ext_user.signature_image
    assert AuditLog.objects.filter(actor=ext_user, action="REMOVE_SIGNATURE").exists()

