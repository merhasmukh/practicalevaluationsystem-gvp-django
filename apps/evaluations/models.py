from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.academics.models import Assignment, Subject
from apps.core.models import utc_now


class Submission(models.Model):
    assignment = models.OneToOneField(Assignment, on_delete=models.CASCADE, related_name="submission")
    github_url = models.CharField(max_length=500)
    commit_hash = models.CharField(max_length=100, default="", blank=True)
    branch = models.CharField(max_length=100, default="main", blank=True)
    documentation = models.TextField(default="", blank=True)
    remarks = models.TextField(default="", blank=True)
    submitted_at = models.DateTimeField(default=utc_now)
    is_late = models.BooleanField(default=False)

    class Meta:
        db_table = "submissions"
        ordering = ["submitted_at"]

    def __str__(self) -> str:
        return f"Submission#{self.id} ({self.assignment})"


class Evaluation(models.Model):
    submission = models.OneToOneField(Submission, on_delete=models.CASCADE, related_name="evaluation")
    evaluator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="evaluations_given",
    )
    code_quality = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    logic = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    output = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    documentation = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    git_usage = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    innovation = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_marks = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    grade = models.CharField(max_length=3, default="F")
    remarks = models.TextField(default="", blank=True)
    suggestions = models.TextField(default="", blank=True)
    published = models.BooleanField(default=False)
    evaluated_at = models.DateTimeField(default=utc_now)

    class Meta:
        db_table = "evaluations"
        ordering = ["-evaluated_at"]

    def __str__(self) -> str:
        return f"Evaluation {self.grade} for {self.submission_id}"


class SubjectHeaderConfig(models.Model):
    subject = models.OneToOneField(Subject, on_delete=models.CASCADE, related_name="header_config")
    institution_name = models.CharField(max_length=200, default="Gujarat Vidyapith")
    department_name = models.CharField(max_length=200, default="Department of Computer Science")
    course_name = models.CharField(max_length=150, default="", blank=True)
    academic_year = models.CharField(max_length=50, default="2026-27")
    subject_teacher = models.CharField(max_length=150, default="", blank=True)
    subject_title = models.CharField(max_length=300, default="", blank=True)
    signature_image = models.ImageField(upload_to="signatures/", null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subject_header_configs"

    @property
    def signature_image_path(self) -> str | None:
        if self.signature_image and hasattr(self.signature_image, "path"):
            return self.signature_image.path
        return None

    def __str__(self) -> str:
        return f"HeaderConfig({self.subject.code})"
