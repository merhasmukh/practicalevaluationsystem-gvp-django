from django.urls import path
from apps.academics import views

app_name = "academics"

urlpatterns = [
    path("admin/", views.admin_workspace, name="admin_workspace"),
    path("admin/program/", views.admin_program_action, name="admin_program_action"),
    path("admin/department/", views.admin_department_action, name="admin_department_action"),
    path("admin/subject/", views.admin_subject_action, name="admin_subject_action"),
    path("admin/subject/template/", views.download_subject_template, name="download_subject_template"),
    path("admin/faculty/", views.admin_faculty_action, name="admin_faculty_action"),
    path("admin/user/", views.admin_user_action, name="admin_user_action"),
    path("admin/user/<int:user_id>/toggle-active/", views.admin_toggle_user_active, name="admin_toggle_user_active"),
    path("admin/user/bulk-toggle-active/", views.admin_bulk_toggle_students_active, name="admin_bulk_toggle_students_active"),
    path("admin/user/promote-semester/", views.admin_promote_students, name="admin_promote_students"),
    path("admin/import/", views.admin_bulk_user_import, name="admin_bulk_user_import"),
    path("admin/import/template/<str:user_type>/", views.download_user_template, name="download_user_template"),
    path("admin/permissions/", views.admin_permission_action, name="admin_permission_action"),
    path("admin/security/unlock/<int:user_id>/", views.admin_unlock_user_account, name="admin_unlock_user_account"),
    path("admin/security/audit-logs.csv", views.admin_export_audit_logs_csv, name="admin_export_audit_logs_csv"),
    path("admin/security/login-logs.csv", views.admin_export_login_logs_csv, name="admin_export_login_logs_csv"),
    path("faculty/", views.faculty_workspace, name="faculty_workspace"),
    path("faculty/practicals/create/", views.faculty_create_practical, name="faculty_create_practical"),
    path("faculty/practicals/<int:practical_id>/update/", views.faculty_update_practical, name="faculty_update_practical"),
    path("faculty/practicals/<int:practical_id>/delete/", views.faculty_delete_practical, name="faculty_delete_practical"),
    path("faculty/practicals/import/", views.faculty_bulk_import_practicals, name="faculty_bulk_import_practicals"),
    path("faculty/practicals/template/", views.download_practical_template, name="download_practical_template"),
    path("faculty/assign/", views.faculty_assign_practical, name="faculty_assign_practical"),
    path("examiner/", views.examiner_workspace, name="examiner_workspace"),
]
