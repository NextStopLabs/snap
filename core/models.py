from django.db import models


class RoutingEngine(models.Model):
    """A Java-based routing engine instance managed via systemd."""

    NAME_CHOICES = [
        ("ORR", "ORR (OpenRailRouting)"),
        ("GraphHopper", "GraphHopper"),
    ]

    name = models.CharField(max_length=50, choices=NAME_CHOICES)
    slug = models.SlugField(max_length=50, unique=True)
    jar_path = models.CharField(max_length=500)
    config_path = models.CharField(max_length=500)
    working_dir = models.CharField(max_length=500)
    graph_cache_dir = models.CharField(max_length=500)
    app_port = models.PositiveIntegerField()
    admin_port = models.PositiveIntegerField()
    java_heap_import = models.CharField(max_length=20, default="14g")
    java_heap_server = models.CharField(max_length=20, default="6g")
    systemd_service_name = models.CharField(max_length=100)
    supported_profiles = models.TextField(
        blank=True,
        help_text="Comma separated list of profiles this engine accepts. "
        "Used to validate profile_override values from the API.",
    )
    is_active = models.BooleanField(
        default=True, help_text="Inactive engines are excluded from mode routing."
    )

    class Meta:
        verbose_name = "Routing engine"
        verbose_name_plural = "Routing engines"
        ordering = ["slug"]

    def __str__(self):
        return f"{self.name} ({self.slug}) :{self.app_port}"

    @property
    def supported_profile_list(self):
        return [p.strip() for p in self.supported_profiles.split(",") if p.strip()]

    @property
    def staging_dir(self):
        return f"{self.working_dir.rstrip('/')}/staging"

    @property
    def log_dir(self):
        return f"{self.working_dir.rstrip('/')}/logs"

    def new_cache_dir(self):
        """Temporary cache folder used during atomic graph imports."""
        return f"{self.graph_cache_dir.rstrip('/')}-new"

    def backup_cache_dir(self):
        return f"{self.graph_cache_dir.rstrip('/')}.backup"


class ModeRouteMapping(models.Model):
    """Maps a public snap API mode to an engine + underlying profile."""

    MODE_CHOICES = [
        ("rail", "Rail (long distance)"),
        ("metro", "Metro / Subway"),
        ("tram", "Tram / Light Rail"),
        ("road", "Road"),
        ("bus", "Bus"),
        ("coach", "Coach"),
    ]

    mode = models.CharField(max_length=20, choices=MODE_CHOICES)
    engine = models.ForeignKey(RoutingEngine, on_delete=models.CASCADE, related_name="mode_mappings")
    engine_profile = models.CharField(
        max_length=100,
        help_text="Profile name passed to the upstream engine, e.g. rail, tramtrain, bus.",
    )
    is_active = models.BooleanField(default=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Mode route mapping"
        verbose_name_plural = "Mode route mappings"
        ordering = ["mode"]

    def __str__(self):
        return f"{self.mode} -> {self.engine.slug}:{self.engine_profile}"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.is_active:
            qs = ModeRouteMapping.objects.filter(mode=self.mode, is_active=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError(
                    f"Another active mapping for mode '{self.mode}' already exists."
                )


class ImportJob(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("DOWNLOADING", "Downloading"),
        ("STOPPING_SERVICE", "Stopping service"),
        ("IMPORTING", "Importing"),
        ("SWAPPING_CACHE", "Swapping cache"),
        ("STARTING_SERVICE", "Starting service"),
        ("COMPLETED", "Completed"),
        ("FAILED", "Failed"),
        ("CANCELLED", "Cancelled"),
    ]

    ACTIVE_STATUSES = {"PENDING", "DOWNLOADING", "IMPORTING", "SWAPPING_CACHE", "STOPPING_SERVICE", "STARTING_SERVICE"}
    RUNNING_STATUSES = ACTIVE_STATUSES - {"PENDING"}

    engine = models.ForeignKey(RoutingEngine, on_delete=models.CASCADE, related_name="import_jobs")
    pbf_source_url = models.CharField(max_length=1000)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="PENDING")
    progress_percent = models.FloatField(default=0.0)
    current_stage = models.CharField(max_length=255, blank=True)
    log_file_path = models.CharField(max_length=500, blank=True)
    pid = models.BigIntegerField(
        null=True, blank=True,
        help_text="PID of the running java import process (or the worker while downloading).",
    )
    delete_pbf_after_import = models.BooleanField(
        default=True, help_text="Protects the 750 GB disk from filling up."
    )
    cancel_requested = models.BooleanField(
        default=False, help_text="Worker kills the running process when this is set."
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Import job"
        verbose_name_plural = "Import jobs"
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.id} {self.engine.slug} {self.status}"

    @property
    def is_running(self):
        return self.status in self.RUNNING_STATUSES

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @property
    def engine_name(self):
        return self.engine.name


class ApiKey(models.Model):
    """Optional token auth for /api/snap/... . While at least one active key
    exists, requests must send `X-API-Key: <key>`. If all keys are inactive,
    the endpoint falls back to public, rate-limited access."""

    name = models.CharField(max_length=100)
    key = models.CharField(max_length=64, unique=True, editable=False)
    is_active = models.BooleanField(default=True)
    rate_limit_per_minute = models.PositiveIntegerField(
        default=0,
        help_text="Requests per minute allowed for this key. 0 = unlimited.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    total_requests = models.BigIntegerField(default=0)

    class Meta:
        verbose_name = "API key"
        verbose_name_plural = "API keys"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({'active' if self.is_active else 'inactive'})"

    def save(self, *args, **kwargs):
        if not self.key:
            import secrets

            self.key = secrets.token_hex(24)
        super().save(*args, **kwargs)
