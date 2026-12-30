"""
Django settings for the snap-platform project.

Tuned for a single Ubuntu 24.04 host (root user) running:
  - ORR          (/root/OpenRailRouting)   ports 8989 / 8990
  - GraphHopper  (/root/GraphHopper)       ports 8991 / 8992
  - snap-platform (this app)               127.0.0.1:8000 via Gunicorn

Environment variables (all optional):
  SNAP_SECRET_KEY                    Django secret key
  SNAP_DEBUG                         "1" to enable DEBUG (default off)
  SNAP_ALLOWED_HOSTS                 comma separated hosts
  SNAP_PUBLIC_ORIGINS                comma separated domains allowed to call
                                     the API without an API key (defaults to
                                     ALLOWED_HOSTS)
  SNAP_UPSTREAM_TIMEOUT              seconds to wait on upstream /match
  SNAP_MIN_DISK_FREE_FACTOR          free-space multiple of PBF size required
  SNAP_LOG_TAIL_LINES                default log tail size in the UI
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    "SNAP_SECRET_KEY", "django-insecure-snap-platform-change-me-in-production"
)

DEBUG = os.environ.get("SNAP_DEBUG", "0").lower() in ("1", "true", "yes")

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get(
        "SNAP_ALLOWED_HOSTS", "localhost,127.0.0.1,snap.nextstoplabs.org"
    ).split(",")
    if h.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "snap_platform.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "snap_platform.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# WhiteNoise: Django serves its own static files (admin CSS, dashboard CSS)
# directly from Gunicorn, so CSS works with or without a proxy location block.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Reverse proxy integration (Traefik / Nginx / Caddy)
# ---------------------------------------------------------------------------
# Trust X-Forwarded-Proto from the proxy so request.is_secure() is correct
# (required for CSRF scheme checks on the admin login over HTTPS).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Admin login forms must post to an explicitly trusted origin over HTTPS.
CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "SNAP_CSRF_TRUSTED_ORIGINS", "https://snap.nextstoplabs.org"
    ).split(",")
    if o.strip()
]

# ---------------------------------------------------------------------------
# snap-platform specific settings
# ---------------------------------------------------------------------------
SNAP_UPSTREAM_TIMEOUT = int(os.environ.get("SNAP_UPSTREAM_TIMEOUT", "120"))

# First-party domains: browser requests whose Origin/Referer matches one of
# these may call the API without an API key. Defaults to ALLOWED_HOSTS.
SNAP_PUBLIC_ORIGINS = [
    h.strip().lower()
    for h in os.environ.get(
        "SNAP_PUBLIC_ORIGINS", ",".join(ALLOWED_HOSTS)
    ).split(",")
    if h.strip()
]

SNAP_MIN_DISK_FREE_FACTOR = float(os.environ.get("SNAP_MIN_DISK_FREE_FACTOR", "2.5"))
SNAP_LOG_TAIL_LINES = int(os.environ.get("SNAP_LOG_TAIL_LINES", "50"))
# Fallback free-space requirement (GB) when the remote server does not expose
# a Content-Length for the PBF.
SNAP_MIN_FREE_GB_FALLBACK = float(os.environ.get("SNAP_MIN_FREE_GB_FALLBACK", "60"))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
}
