from django.urls import path
from apps.reports import views

app_name = "reports"

urlpatterns = [
    path("subject/<int:subject_id>/master-pdf/", views.download_master_pdf, name="master_pdf"),
    path("subject/<int:subject_id>/student/<int:student_id>/pdf/", views.download_student_pdf, name="student_pdf"),
    path("admin/export/csv/", views.admin_export_csv, name="admin_export_csv"),
    path("admin/export/xlsx/", views.admin_export_xlsx, name="admin_export_xlsx"),
    path("admin/export/pdf/", views.admin_export_pdf, name="admin_export_pdf"),
]
