from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.core.models import utc_now


class Department(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=20, unique=True)

    class Meta:
        db_table = "departments"
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"


class Program(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=150, unique=True)
    duration_months = models.IntegerField(default=24)
    total_semesters = models.IntegerField(default=4)
    department = models.ForeignKey(
        Department,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="programs",
    )

    class Meta:
        db_table = "programs"
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"


class Subject(models.Model):
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=150)
    semester = models.IntegerField()
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="subjects")
    program = models.ForeignKey(
        Program,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subjects",
    )
    credits = models.FloatField(null=True, blank=True)
    subject_type = models.CharField(max_length=40, default="Practical", blank=True)
    status = models.CharField(max_length=20, default="Active", blank=True)

    class Meta:
        db_table = "subjects"
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} · {self.name}"


class FacultySubject(models.Model):
    faculty = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="faculty_subjects",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="faculty_subjects",
    )
    assigned_at = models.DateTimeField(default=utc_now)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_faculty_links",
    )

    class Meta:
        db_table = "faculty_subjects"
        unique_together = ("faculty", "subject")

    def __str__(self) -> str:
        return f"{self.faculty.username} -> {self.subject.code}"


class Practical(models.Model):
    DIFFICULTY_CHOICES = [
        ("Easy", "Easy"),
        ("Medium", "Medium"),
        ("Hard", "Hard"),
    ]

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="practicals")
    practical_number = models.IntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField(default="", blank=True)
    learning_outcome = models.TextField(default="", blank=True)
    difficulty = models.CharField(max_length=20, choices=DIFFICULTY_CHOICES, default="Medium")
    max_marks = models.IntegerField(default=100)
    grade = models.CharField(max_length=3, default="A")
    submission_days = models.IntegerField(default=7)
    submission_date = models.DateField(null=True, blank=True)
    unit_name = models.CharField(max_length=100, null=True, blank=True)
    practical_code = models.CharField(max_length=30, null=True, blank=True)
    assigned_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_practicals",
    )

    class Meta:
        db_table = "practicals"
        unique_together = ("subject", "practical_number")
        ordering = ["subject__code", "practical_number"]

    def __str__(self) -> str:
        return f"{self.subject.code} · P{self.practical_number} · {self.title}"


class Assignment(models.Model):
    STATUS_CHOICES = [
        ("Assigned", "Assigned"),
        ("Submitted", "Submitted"),
        ("Late", "Late"),
        ("Evaluated", "Evaluated"),
    ]

    practical = models.ForeignKey(Practical, on_delete=models.CASCADE, related_name="assignments")
    student = models.ForeignKey("accounts.Student", on_delete=models.CASCADE, related_name="assignments")
    assigned_at = models.DateTimeField(default=utc_now)
    deadline = models.DateTimeField()
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default="Assigned", db_index=True)

    class Meta:
        db_table = "assignments"
        unique_together = ("practical", "student")
        ordering = ["deadline", "id"]

    def __str__(self) -> str:
        return f"{self.student.enrollment_no} - {self.practical}"
