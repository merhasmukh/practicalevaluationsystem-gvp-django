from django.urls import path
from apps.evaluations import views

app_name = "evaluations"

urlpatterns = [
    path("student/", views.student_practicals_view, name="student_practicals"),
    path("student/<int:assignment_id>/submit/", views.student_submit_practical, name="student_submit"),
    path("student/<int:assignment_id>/delete/", views.student_delete_submission, name="student_delete"),
    path("faculty/submission/<int:submission_id>/grade/", views.faculty_publish_evaluation, name="faculty_grade"),
    path("faculty/submission/<int:submission_id>/ai-analyze/", views.faculty_ai_analyze, name="faculty_ai_analyze"),
    path("faculty/pdf-header/<int:subject_id>/", views.faculty_update_pdf_header, name="faculty_pdf_header"),
    path("faculty/signature/<int:subject_id>/", views.faculty_upload_signature, name="faculty_signature"),
]
