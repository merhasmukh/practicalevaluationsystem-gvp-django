from __future__ import annotations

import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.academics.models import Department, Program
from apps.accounts.models import User
from apps.accounts.services import (
    authenticate_google_user,
    authenticate_user_credentials,
    change_user_password,
    consume_password_reset,
    create_password_reset,
    exchange_code_for_user_info,
    get_client_ip,
    get_google_auth_url,
    is_google_auth_configured,
    parse_enrollment_from_email,
    register_google_faculty,
    register_google_student,
    register_student,
    send_password_reset_email,
    update_user_signature,
    verify_password_reset,
)


def _google_redirect_uri(request) -> str:
    if settings.GOOGLE_REDIRECT_URI:
        return settings.GOOGLE_REDIRECT_URI
    return request.build_absolute_uri(reverse("accounts:google_callback"))


@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    if request.method == "POST":
        identifier = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        if not identifier or not password:
            messages.error(request, "Please enter both your username/email and password.")
        else:
            user = authenticate_user_credentials(
                identifier,
                password,
                ip=get_client_ip(request),
                browser=request.META.get("HTTP_USER_AGENT"),
            )
            if user is None:
                messages.error(
                    request,
                    "Invalid credentials or your account has been locked. Please check your username/password and try again.",
                )
            else:
                auth_login(request, user, backend="apps.accounts.backends.TPEMSAuthBackend")
                return redirect(request.GET.get("next") or "dashboard:home")

    google_url = ""
    if settings.ENABLE_GOOGLE_LOGIN and is_google_auth_configured():
        state = secrets.token_urlsafe(24)
        request.session["google_oauth_state"] = state
        google_url = get_google_auth_url(state=state, redirect_uri=_google_redirect_uri(request))

    return render(
        request,
        "accounts/login.html",
        {"google_url": google_url},
    )


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect("accounts:login")


@login_required
@require_POST
def switch_view_mode(request):
    if request.user.role and request.user.role.name == "Administrator":
        target = request.POST.get("active_view", "Administrator")
        if target in ("Administrator", "Faculty"):
            request.session["active_view"] = target
    return redirect("dashboard:home")


@require_http_methods(["GET", "POST"])
def student_register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    departments = list(Department.objects.order_by("name"))
    selected_dept_id = request.POST.get("department_id") or request.GET.get("department_id")
    if selected_dept_id:
        programs = list(Program.objects.filter(department_id=selected_dept_id).order_by("code"))
        if not programs:
            programs = list(Program.objects.order_by("code"))
    else:
        programs = list(
            Program.objects.filter(department=departments[0]).order_by("code")
            if departments
            else Program.objects.order_by("code")
        )
        if not programs:
            programs = list(Program.objects.order_by("code"))

    selected_prog_id = request.POST.get("program_id") or (programs[0].id if programs else None)
    sel_prog = Program.objects.filter(id=selected_prog_id).first() if selected_prog_id else None
    max_semesters = sel_prog.total_semesters if sel_prog else 8

    form_data = {
        "email": request.POST.get("email", ""),
        "full_name": request.POST.get("full_name", ""),
        "department_id": int(selected_dept_id) if selected_dept_id else (departments[0].id if departments else None),
        "program_id": int(selected_prog_id) if selected_prog_id else None,
        "semester": int(request.POST.get("semester", 1)) if request.POST.get("semester") else 1,
    }

    if request.method == "POST":
        user, err = register_student(
            email=form_data["email"],
            password=request.POST.get("password", ""),
            confirm_password=request.POST.get("confirm_password", ""),
            full_name=form_data["full_name"],
            program_id=form_data["program_id"] or 0,
            semester=form_data["semester"],
            ip=get_client_ip(request),
        )
        if err:
            messages.error(request, err)
        else:
            auth_login(request, user, backend="apps.accounts.backends.TPEMSAuthBackend")
            messages.success(request, "Account created! Welcome to TPEMS.")
            return redirect("dashboard:home")

    return render(
        request,
        "accounts/register.html",
        {
            "departments": departments,
            "programs": programs,
            "semesters": list(range(1, max_semesters + 1)),
            "form_data": form_data,
            "enrollment_preview": parse_enrollment_from_email(form_data["email"]),
        },
    )


def program_options_partial(request):
    dept_id = request.GET.get("department_id")
    programs = list(Program.objects.filter(department_id=dept_id).order_by("code")) if dept_id else []
    if not programs:
        programs = list(Program.objects.order_by("code"))
    return render(request, "accounts/partials/program_options.html", {"programs": programs})


def google_callback_view(request):
    if not settings.ENABLE_GOOGLE_LOGIN:
        messages.error(request, "Google Sign-In is disabled on this deployment.")
        return redirect("accounts:login")

    err_param = request.GET.get("error")
    if err_param:
        messages.error(request, f"Google Sign-In failed: {request.GET.get('error_description') or err_param}")
        return redirect("accounts:login")

    code = request.GET.get("code")
    if not code:
        messages.error(request, "Missing Google authorization code.")
        return redirect("accounts:login")

    expected_state = request.session.pop("google_oauth_state", None)
    got_state = request.GET.get("state")
    if expected_state and got_state != expected_state:
        messages.error(request, "Invalid OAuth state. Please try signing in again.")
        return redirect("accounts:login")

    google_info, exchange_err = exchange_code_for_user_info(code, redirect_uri=_google_redirect_uri(request))
    if not google_info:
        messages.error(request, exchange_err or "Failed to authenticate with Google.")
        return redirect("accounts:login")

    ip = get_client_ip(request)
    oauth_user, oauth_err = authenticate_google_user(google_info, ip=ip)
    if oauth_user:
        auth_login(request, oauth_user, backend="apps.accounts.backends.TPEMSAuthBackend")
        return redirect("dashboard:home")

    if oauth_err in ("FIRST_TIME_STUDENT_SETUP", "NEEDS_STUDENT_PROFILE"):
        request.session["google_pending_registration"] = google_info
        return redirect("accounts:google_onboarding")

    if oauth_err == "FIRST_TIME_FACULTY_SETUP":
        faculty_user, reg_err = register_google_faculty(google_info, ip=ip)
        if faculty_user:
            auth_login(request, faculty_user, backend="apps.accounts.backends.TPEMSAuthBackend")
            return redirect("dashboard:home")
        messages.error(request, reg_err or "Faculty account creation failed.")
        return redirect("accounts:login")

    messages.error(request, oauth_err or "Google authentication failed.")
    return redirect("accounts:login")


@require_http_methods(["GET", "POST"])
def google_onboarding_view(request):
    google_info = request.session.get("google_pending_registration")
    if not google_info:
        return redirect("accounts:login")

    email = (google_info.get("email") or "").strip()
    enrollment_no = parse_enrollment_from_email(email) or email.split("@")[0].split(".gvp")[0]
    departments = list(Department.objects.order_by("name"))
    programs = list(Program.objects.order_by("code"))

    if request.method == "POST":
        if "cancel" in request.POST:
            request.session.pop("google_pending_registration", None)
            return redirect("accounts:login")
        full_name = request.POST.get("full_name", "").strip()
        program_id = int(request.POST.get("program_id") or 0)
        semester = int(request.POST.get("semester") or 1)
        if not full_name:
            messages.error(request, "Please enter your full name.")
        else:
            user, err = register_google_student(
                google_info=google_info,
                program_id=program_id,
                semester=semester,
                full_name=full_name,
                ip=get_client_ip(request),
            )
            if err:
                messages.error(request, err)
            else:
                request.session.pop("google_pending_registration", None)
                auth_login(request, user, backend="apps.accounts.backends.TPEMSAuthBackend")
                messages.success(request, "Profile setup complete!")
                return redirect("dashboard:home")

    return render(
        request,
        "accounts/onboarding.html",
        {
            "email": email,
            "enrollment_no": enrollment_no,
            "default_name": (google_info.get("name") or enrollment_no).strip(),
            "departments": departments,
            "programs": programs,
            "semesters": list(range(1, 9)),
        },
    )


@require_http_methods(["GET", "POST"])
def password_reset_request_view(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user:
            _, raw_token = create_password_reset(user)
            reset_url = request.build_absolute_uri(reverse("accounts:password_reset_confirm", args=[raw_token]))
            try:
                send_password_reset_email(user, reset_url)
            except Exception:
                pass
        messages.success(request, "If an account with that email exists, a password reset link has been sent.")
        return redirect("accounts:login")
    return render(request, "accounts/password_reset_request.html")


@require_http_methods(["GET", "POST"])
def password_reset_confirm_view(request, token: str):
    user = verify_password_reset(token)
    if not user:
        messages.error(request, "This password reset link is invalid or has expired.")
        return redirect("accounts:login")
    if request.method == "POST":
        pw1 = request.POST.get("password", "")
        pw2 = request.POST.get("confirm_password", "")
        if pw1 != pw2:
            messages.error(request, "Passwords do not match.")
        else:
            ok, msg = consume_password_reset(token, pw1)
            if ok:
                messages.success(request, msg)
                return redirect("accounts:login")
            messages.error(request, msg)
    return render(request, "accounts/password_reset_confirm.html", {"token": token})


SIGNATURE_ROLES = {"Faculty", "External Examiner", "Coordinator", "Administrator"}


@login_required
@require_http_methods(["GET", "POST"])
def profile_view(request):
    from apps.academics.services import subjects_for_faculty

    user = request.user
    role_name = user.role.name if getattr(user, "role", None) else ""
    can_manage_signature = role_name in SIGNATURE_ROLES
    student_profile = getattr(user, "student", None)
    assigned_subjects = subjects_for_faculty(user) if can_manage_signature else []

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "change_password":
            ok, msg = change_user_password(
                user=user,
                current_password=request.POST.get("current_password", ""),
                new_password=request.POST.get("new_password", ""),
                confirm_password=request.POST.get("confirm_password", ""),
            )
            if ok:
                update_session_auth_hash(request, user)
                messages.success(request, msg)
                return redirect("accounts:profile")
            messages.error(request, msg)
        elif action in {"upload_signature", "remove_signature"}:
            if not can_manage_signature:
                messages.error(request, "Only faculty, examiners, and administrators can manage a digital signature.")
                return redirect("accounts:profile")
            ok, msg = update_user_signature(
                user=user,
                sig_file=request.FILES.get("signature_image"),
                remove=(action == "remove_signature"),
            )
            if ok:
                messages.success(request, msg)
                return redirect("accounts:profile")
            messages.error(request, msg)

    return render(
        request,
        "accounts/profile.html",
        {
            "profile_user": user,
            "role_name": role_name,
            "student_profile": student_profile,
            "assigned_subjects": assigned_subjects,
            "can_manage_signature": can_manage_signature,
        },
    )
