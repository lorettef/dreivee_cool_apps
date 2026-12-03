from django.db import models

from .rag.models import DriverShiftContext, RagDocument, RagEmbedding, RagSource, RagSourceRun, RagSourceVersion


class DemoRide(models.Model):
    id = models.UUIDField(primary_key=True)
    owner = models.UUIDField(null=True, editable=False)
    revision = models.PositiveIntegerField(default=0)
    state = models.JSONField(default=dict)
    last_request = models.UUIDField(null=True)
    last_reply = models.TextField(blank=True)


class AIRequestBudget(models.Model):
    id = models.UUIDField(primary_key=True)
    maximum = models.PositiveIntegerField()
    used = models.PositiveIntegerField(default=0)
    limits = models.JSONField(default=dict)
    attempts = models.JSONField(default=dict)
    closed = models.BooleanField(default=False)


class FinalReplay(models.Model):
    ride = models.OneToOneField(DemoRide, on_delete=models.CASCADE, primary_key=True)
    timeline = models.JSONField()


class DemoDriverPreferences(models.Model):
    id = models.UUIDField(primary_key=True)
    conditions = models.JSONField(default=dict)


class Event(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        CANCELLED = "cancelled", "Cancelled"

    id = models.BigAutoField(primary_key=True)
    source = models.CharField(max_length=80)
    source_event_id = models.CharField(max_length=160)
    source_url = models.URLField(max_length=500)
    title = models.CharField(max_length=255)
    category = models.CharField(max_length=80, blank=True)
    venue = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    district = models.CharField(max_length=100, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SCHEDULED)
    expected_attendance = models.PositiveIntegerField(null=True, blank=True)
    venue_capacity = models.PositiveIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source", "source_event_id"], name="event_unique_source_id"),
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True) | models.Q(ends_at__gt=models.F("starts_at")),
                name="event_end_after_start",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(latitude__isnull=True, longitude__isnull=True)
                    | models.Q(
                        latitude__isnull=False, longitude__isnull=False,
                        latitude__gte=-90, latitude__lte=90, longitude__gte=-180, longitude__lte=180,
                    )
                ),
                name="event_valid_coordinates",
            ),
        ]
        indexes = [models.Index(fields=["status", "ends_at"], name="event_status_end_idx")]
