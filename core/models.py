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
    """Maps a public snap API mode to an engine + underlying profile, plus the
    per-mode map-matching/routing tuning applied to every /api/snap/{mode}
    request (editable live in Django Admin)."""

    MODE_CHOICES = [
        ("rail", "Rail (long distance)"),
        ("metro", "Metro / Subway"),
        ("tram", "Tram / Light Rail"),
        ("road", "Road"),
        ("bus", "Bus"),
        ("coach", "Coach"),
    ]

    ENDPOINT_TYPE_CHOICES = [
        ("match", "Map Matching (/match)"),
        ("route", "Point-to-Point Routing (/route)"),
    ]

    mode = models.CharField(max_length=20, choices=MODE_CHOICES)
    engine = models.ForeignKey(RoutingEngine, on_delete=models.CASCADE, related_name="mode_mappings")
    engine_profile = models.CharField(
        max_length=100,
        help_text="Profile name passed to the upstream engine, e.g. rail, tramtrain, bus.",
    )
    default_gps_accuracy = models.FloatField(
        default=10.0,
        help_text="GPS accuracy in meters passed to /match (e.g., 5.0 for exact road/stop pins "
        "so parallel lanes don't jump; 15-25 for noisy live GPS).",
    )
    transition_probability_beta = models.FloatField(
        default=2.0,
        help_text="HMM transition beta parameter (higher = penalizes detours/lane jumps more strongly).",
    )
    max_visited_nodes = models.IntegerField(
        default=3000,
        help_text="Max nodes searched between consecutive points.",
    )
    endpoint_type = models.CharField(
        max_length=16,
        choices=ENDPOINT_TYPE_CHOICES,
        default="match",
        help_text="'match' snaps dense GPS traces via /match; 'route' connects sparse stops "
        "point-to-point via /route (e.g. bus stops instead of dense GPS pings).",
    )
    dynamic_custom_model_json = models.JSONField(
        blank=True,
        null=True,
        help_text="Optional JSON custom_model override sent dynamically per request "
        "(for flexible profiles without rebuilding graph-cache). On /route it is "
        "fully supported (GraphHopper flex); on /match it is sent as a JSON body "
        "and requires an engine build that accepts JSON map-matching requests.",
    )
    allow_request_override = models.BooleanField(
        default=True,
        help_text="Allow API callers to override gps_accuracy via query param or JSON payload.",
    )
    is_active = models.BooleanField(default=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Mode route mapping"
        verbose_name_plural = "Mode route mappings"
        ordering = ["mode"]

    def __str__(self):
        return f"{self.mode} -> {self.engine.slug}:{self.engine_profile}"

    @property
    def mode_slug(self):
        """Public mode identifier (used by the Admin list and cache keys)."""
        return self.mode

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
        if self.default_gps_accuracy is not None and self.default_gps_accuracy <= 0:
            raise ValidationError({"default_gps_accuracy": "GPS accuracy must be > 0 meters."})
        if self.transition_probability_beta is not None and self.transition_probability_beta <= 0:
            raise ValidationError({"transition_probability_beta": "Beta must be > 0."})
        if self.max_visited_nodes is not None and self.max_visited_nodes < 1:
            raise ValidationError({"max_visited_nodes": "Must be at least 1 node."})
        if self.dynamic_custom_model_json is not None and not isinstance(
            self.dynamic_custom_model_json, dict
        ):
            raise ValidationError(
                {"dynamic_custom_model_json": "custom_model must be a JSON object ({...})."}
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
    """Mandatory token auth for /api/snap/{mode} and /api/modes. Every request
    must send `X-API-Key: <key>` (or `Authorization: Bearer <key>`); keys are
    created in Django Admin."""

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


def normalize_domain(value: str) -> str:
    """Lowercase and reduce a pasted URL to its bare hostname
    ("https://Snap.Example.com/map" -> "snap.example.com")."""
    from urllib.parse import urlparse

    value = (value or "").strip().lower()
    if "://" in value:
        try:
            value = urlparse(value).hostname or value
        except ValueError:
            pass
    return value.rstrip("/")


class PublicOrigin(models.Model):
    """First-party domains allowed to call the API without an API key.

    Matched against the browser-supplied Origin/Referer host. Consulted
    together with the SNAP_PUBLIC_ORIGINS setting (both allowlists apply).
    """

    domain = models.CharField(
        max_length=255,
        unique=True,
        help_text="Bare hostname, e.g. snap.example.com. A pasted URL is "
        "reduced to its hostname automatically.",
    )
    include_subdomains = models.BooleanField(
        default=False,
        help_text="Also allow every subdomain of this host.",
    )
    is_active = models.BooleanField(default=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "authorized domain"
        verbose_name_plural = "authorized domains"
        ordering = ["domain"]

    def __str__(self):
        suffix = " (incl. subdomains)" if self.include_subdomains else ""
        return f"{self.domain}{suffix}"

    def matches(self, host: str) -> bool:
        host = (host or "").lower()
        if host == self.domain:
            return True
        return self.include_subdomains and host.endswith(f".{self.domain}")

    def save(self, *args, **kwargs):
        self.domain = normalize_domain(self.domain)
        super().save(*args, **kwargs)
