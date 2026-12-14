from datetime import datetime, timezone
from django.db import models


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AuditLog(models.Model):
    actor = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=100, db_index=True)
    entity = models.CharField(max_length=80)
    entity_id = models.IntegerField(null=True, blank=True)
    details = models.TextField(default="", blank=True)
    created_at = models.DateTimeField(default=utc_now, db_index=True)

    class Meta:
        db_table = "audit_logs"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.action} on {self.entity}#{self.entity_id}"


def audit(actor, action: str, entity: str, entity_id: int | None = None, details: str = "") -> None:
    actor_id = actor.id if hasattr(actor, "id") else actor
    AuditLog.objects.create(
        actor_id=actor_id,
        action=action,
        entity=entity,
        entity_id=entity_id,
        details=details or "",
    )
