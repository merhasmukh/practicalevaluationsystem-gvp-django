import secrets
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.academics.models import Department, Program
from apps.accounts.models import Permission, Role, RolePermission, User
from apps.accounts.services import hash_password

LOGIN_ROLES = ["Administrator", "Faculty", "Student", "External Examiner", "Coordinator"]

CORE_PERMISSIONS = {
    "admin.access": ("Access administrator workspace and management features", ["Administrator"]),
    "faculty.access": ("Access the faculty workspace and manage assigned subjects", ["Administrator", "Faculty"]),
    "student.access": ("Access the student practicals and dashboard views", ["Administrator", "Student"]),
}


class Command(BaseCommand):
    help = "Idempotently bootstrap RBAC roles, permissions, base academic master data, and admin accounts."

    @transaction.atomic
    def handle(self, *args, **options):
        roles = {name: Role.objects.get_or_create(name=name)[0] for name in LOGIN_ROLES}

        for code, (description, role_names) in CORE_PERMISSIONS.items():
            perm, created = Permission.objects.get_or_create(code=code, defaults={"description": description})
            if not created and perm.description != description:
                perm.description = description
                perm.save(update_fields=["description"])
            for rname in role_names:
                RolePermission.objects.get_or_create(role=roles[rname], permission=perm)

        self.stdout.write(self.style.SUCCESS(f"Permissions synced: {', '.join(CORE_PERMISSIONS)}"))

        department, _ = Department.objects.get_or_create(
            code="CS",
            defaults={"name": "Department of Computer Science"},
        )
        Program.objects.get_or_create(
            code="MCA",
            defaults={
                "name": "Master of Computer Applications",
                "duration_months": 24,
                "total_semesters": 4,
                "department": department,
            },
        )

        admin_role = roles["Administrator"]
        admin_emails = list(settings.TPEMS_ADMIN_EMAILS)
        admin_pw = (settings.TPEMS_ADMIN_PASSWORD or "").strip()
        if not admin_pw:
            self.stdout.write(
                self.style.WARNING(
                    "ADMIN_PASSWORD is not set; using a random fallback password for seeded admins."
                )
            )
            admin_pw = secrets.token_urlsafe(16)

        if not admin_emails:
            self.stdout.write("Notice: No ADMIN_EMAILS configured.")
            return

        for email in admin_emails:
            user = User.objects.filter(email__iexact=email).first()
            if not user:
                User.objects.create(
                    username=email,
                    full_name=f"Admin ({email.split('@')[0]})",
                    email=email.lower(),
                    password=hash_password(admin_pw),
                    role=admin_role,
                    is_active=True,
                    is_staff=True,
                    is_superuser=True,
                )
                self.stdout.write(self.style.SUCCESS(f"Administrator account provisioned: {email}"))
            else:
                user.role = admin_role
                user.is_active = True
                user.is_staff = True
                user.is_superuser = True
                user.password = hash_password(admin_pw)
                user.save()
                self.stdout.write(self.style.SUCCESS(f"Administrator account updated: {email}"))
