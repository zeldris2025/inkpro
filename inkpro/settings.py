"""Django settings for InkPro.

Environment driven. Copy ``.env.example`` to ``.env`` and adjust per
environment (dev / staging / prod). SQLite is the zero-config default so the
project runs straight after a clone; set ``DATABASE_URL`` to a ``postgres://``
DSN to switch.
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import environ

from .database import resolve_database_url
from .media import on_azure_app_service, resolve_media_root
from .origins import trusted_origins
from .secret import resolve_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent

#: Running on Azure App Service, i.e. in production. There, a missing
#: application setting must fall back to a safe value, never to a development
#: one: the site once ran in production with DEBUG on and any Host accepted,
#: simply because those settings had not been added in the portal.
ON_APP_SERVICE = on_azure_app_service(os.environ)

#: The public domain, used when App Service has no SITE_URL/ALLOWED_HOSTS set.
PRODUCTION_DOMAIN = 'inkprosamoa.com'

env = environ.Env(
    DEBUG=(bool, not ON_APP_SERVICE),
    ALLOWED_HOSTS=(list, []),
    CSRF_TRUSTED_ORIGINS=(list, []),
    SECRET_KEY=(str, ''),
    DATABASE_URL=(str, f'sqlite:///{BASE_DIR / "db.sqlite3"}'),
    CELERY_BROKER_URL=(str, ''),
    EMAIL_BACKEND=(str, 'django.core.mail.backends.console.EmailBackend'),
    EMAIL_HOST=(str, ''),
    EMAIL_PORT=(int, 587),
    EMAIL_HOST_USER=(str, ''),
    EMAIL_HOST_PASSWORD=(str, ''),
    EMAIL_USE_TLS=(bool, True),
    MS_GRAPH_TENANT_ID=(str, ''),
    MS_GRAPH_CLIENT_ID=(str, ''),
    MS_GRAPH_CLIENT_SECRET=(str, ''),
    MS_GRAPH_SENDER=(str, 'inkpro@ahliki.com'),
    MS_GRAPH_SAVE_TO_SENT_ITEMS=(bool, True),
    MS_GRAPH_TIMEOUT=(int, 20),
    DEFAULT_FROM_EMAIL=(str, 'InkPro <inkpro@ahliki.com>'),
    STAFF_NOTIFY_EMAILS=(list, ['inkpro@ahliki.com']),
    SESSION_IDLE_TIMEOUT=(int, 180),
    QUOTE_MANAGER_EMAILS=(list, ['ivana@ahliki.com']),
    SLACK_WEBHOOK_URL=(str, ''),
    WEEKLY_REPORT_FROM_EMAIL=(str, 'InkPro Agent <agent@ahliki.com>'),
    WEEKLY_REPORT_SCHEDULER=(str, ''),
    SITE_URL=(str, f'https://{PRODUCTION_DOMAIN}' if ON_APP_SERVICE else 'http://localhost:8000'),
    GST_RATE=(str, '0.15'),
    QUOTE_VALID_DAYS=(int, 30),
    ENABLE_3D_HERO=(bool, False),
    GA_MEASUREMENT_ID=(str, 'G-K4TB11CWV8' if ON_APP_SERVICE else ''),
    MEDIA_ROOT=(str, ''),
    CONN_MAX_AGE=(int, 0),
    LAUNCH_PROMO_ENABLED=(bool, True),
    WHITE_SUNDAY_BANNER=(bool, True),
    LAUNCH_PROMO_TEXT=(str, 'We just launched — our first 20 sales will receive a massive 50% discount'),
    CURRENCY_CODE=(str, 'WST'),
    CURRENCY_NAME=(str, 'Samoan Tala'),
)

environ.Env.read_env(BASE_DIR / '.env')

# Never the published development key in production: see secret.py.
SECRET_KEY = resolve_secret_key(env('SECRET_KEY'), ON_APP_SERVICE)

# Never on in production. Debug pages show tracebacks, local variables, SQL
# and settings to anyone who can make a page fail, so on App Service DEBUG is
# off even if an application setting asks for it.
DEBUG = env('DEBUG') and not ON_APP_SERVICE


def _default_hosts():
    """Hosts to accept when ALLOWED_HOSTS is not set.

    Locally, anything (it is only reachable from this machine). On App
    Service, only the site's own names: accepting any Host lets an attacker
    put their own domain into the links Django builds, password-reset links
    included, and so receive the reset token.
    """
    if not ON_APP_SERVICE:
        return ['*']
    hosts = [PRODUCTION_DOMAIN, f'www.{PRODUCTION_DOMAIN}']
    site_host = urlsplit(env('SITE_URL')).hostname
    if site_host and site_host not in hosts:
        hosts.append(site_host)
    azure_host = os.environ.get('WEBSITE_HOSTNAME', '')  # <app>.azurewebsites.net
    if azure_host and azure_host not in hosts:
        hosts.append(azure_host)
    return hosts


ALLOWED_HOSTS = env('ALLOWED_HOSTS') or _default_hosts()
# A host trusted to serve the site is trusted to post to it; see origins.py.
CSRF_TRUSTED_ORIGINS = trusted_origins(
    ALLOWED_HOSTS, env('SITE_URL'), env('CSRF_TRUSTED_ORIGINS')
)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'rest_framework',
    'main',
]

MIDDLEWARE = [
    # First, so App Service's own health and warm-up probes (which reach the
    # container on its internal address, over plain HTTP) are answered before
    # the Host check and the HTTPS redirect would turn them away.
    'main.middleware.PlatformProbeMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    # Uploaded media. Django only routes MEDIA_URL when DEBUG is on, so without
    # this every photo and artwork file 404s in production.
    'main.middleware.MediaFilesMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    # Signs people out after a few minutes without activity.
    'main.sessions.IdleSignOutMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# WhiteNoise is only needed when serving static files without a CDN/Nginx in
# front. Drop the middleware rather than hard-failing if it is not installed.
try:  # pragma: no cover - import guard
    import whitenoise  # noqa: F401
except ImportError:  # pragma: no cover
    MIDDLEWARE.remove('whitenoise.middleware.WhiteNoiseMiddleware')
    MIDDLEWARE.remove('main.middleware.MediaFilesMiddleware')

ROOT_URLCONF = 'inkpro.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'main.context_processors.site_settings',
            ],
        },
    },
]

WSGI_APPLICATION = 'inkpro.wsgi.application'

# Azure's Service Connector injects AZURE_POSTGRESQL_* rather than
# DATABASE_URL, so reading only DATABASE_URL would fall back to SQLite on a
# correctly-provisioned App Service — and then fail with "no such table".
DATABASES = {
    'default': env.db_url_config(
        resolve_database_url(default=f'sqlite:///{BASE_DIR / "db.sqlite3"}')
    )
}
DATABASES['default'].setdefault('ATOMIC_REQUESTS', False)

# Reusing connections matters on a managed Postgres: opening one per request
# adds latency and burns the instance's connection allowance. Health checks
# stop a reused-but-dead connection from failing the request after a failover.
if DATABASES['default']['ENGINE'].endswith('postgresql'):
    DATABASES['default']['CONN_MAX_AGE'] = env('CONN_MAX_AGE') or 60
    DATABASES['default']['CONN_HEALTH_CHECKS'] = True
    # Azure Database for PostgreSQL refuses connections without TLS.
    DATABASES['default'].setdefault('OPTIONS', {}).setdefault('sslmode', 'require')

# Sign-in accepts the username or the email address, in any case. See
# main/auth_backends.py for why.
AUTHENTICATION_BACKENDS = [
    'main.auth_backends.CaseInsensitiveUsernameOrEmailBackend',
    'django.contrib.auth.backends.ModelBackend',
]

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# en-nz is used only for its date and number formatting (d/m/Y); Django has no
# en-ws locale. The business, its currency and its clock are Samoan.
LANGUAGE_CODE = 'en-nz'
TIME_ZONE = 'Pacific/Apia'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
# The manifest storage requires `collectstatic` to have run, so it is only
# used in production; dev and the test suite serve files straight from disk.
_use_manifest = (
    not DEBUG and 'whitenoise.middleware.WhiteNoiseMiddleware' in MIDDLEWARE
)
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        if _use_manifest
        else 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}

MEDIA_URL = '/media/'
# Not simply BASE_DIR/media: on Azure App Service that path is inside the tree
# a deployment replaces, so every uploaded image would be lost on the next
# push while its database row survived. See media.py — an explicit MEDIA_ROOT
# still wins.
MEDIA_ROOT = resolve_media_root(BASE_DIR, env('MEDIA_ROOT'))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'my_quotes'
LOGOUT_REDIRECT_URL = 'home'

# --- Email -----------------------------------------------------------------
EMAIL_BACKEND = env('EMAIL_BACKEND')
EMAIL_HOST = env('EMAIL_HOST')
EMAIL_PORT = env('EMAIL_PORT')
EMAIL_HOST_USER = env('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD')
EMAIL_USE_TLS = env('EMAIL_USE_TLS')
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL')
STAFF_NOTIFY_EMAILS = env('STAFF_NOTIFY_EMAILS')
#: The manager(s) every quote goes to for approval, whether or not their
#: account carries this address. Approving still needs a Manager login.
QUOTE_MANAGER_EMAILS = env('QUOTE_MANAGER_EMAILS')
SLACK_WEBHOOK_URL = env('SLACK_WEBHOOK_URL')

# Microsoft 365 sending via Graph (see main/graph_mail.py). Used only when
# EMAIL_BACKEND is main.graph_mail.GraphEmailBackend; the EMAIL_HOST settings
# above are ignored in that case. MS_GRAPH_SENDER is the mailbox messages are
# sent from — it must be a real Microsoft 365 mailbox, and should match the
# address in DEFAULT_FROM_EMAIL.
MS_GRAPH_TENANT_ID = env('MS_GRAPH_TENANT_ID')
MS_GRAPH_CLIENT_ID = env('MS_GRAPH_CLIENT_ID')
MS_GRAPH_CLIENT_SECRET = env('MS_GRAPH_CLIENT_SECRET')
MS_GRAPH_SENDER = env('MS_GRAPH_SENDER')
MS_GRAPH_SAVE_TO_SENT_ITEMS = env('MS_GRAPH_SAVE_TO_SENT_ITEMS')
MS_GRAPH_TIMEOUT = env('MS_GRAPH_TIMEOUT')

# --- Management report -------------------------------------------------------
# The summary emailed to the recipients listed in the admin (Main > Report
# recipients) on the schedule set there (Main > Report schedule), with the
# report attached as a PDF and a PNG. It is sent from its own mailbox; under
# Graph, the app registration must be allowed to send as that mailbox too.
# See main/weekly_report.py.
WEEKLY_REPORT_FROM_EMAIL = env('WEEKLY_REPORT_FROM_EMAIL')
#: Run the in-app scheduler (main/scheduler.py): on by default on App Service,
#: where there is no Celery beat. "true"/"false" overrides that.
WEEKLY_REPORT_SCHEDULER = env('WEEKLY_REPORT_SCHEDULER')

# --- Celery ----------------------------------------------------------------
# With no broker configured, ``main.tasks`` runs work inline so that a fresh
# checkout still sends email and builds PDFs without extra infrastructure.
CELERY_BROKER_URL = env('CELERY_BROKER_URL')
CELERY_TASK_ALWAYS_EAGER = not CELERY_BROKER_URL
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_RESULT_BACKEND = CELERY_BROKER_URL or None
CELERY_TIMEZONE = TIME_ZONE

# --- Business rules --------------------------------------------------------
SITE_URL = env('SITE_URL').rstrip('/')
GST_RATE = env('GST_RATE')
QUOTE_VALID_DAYS = env('QUOTE_VALID_DAYS')

# Prices are quoted in Samoan Tala. WST shares the "$" symbol, so the code and
# name are surfaced wherever the amount could otherwise be read as some other
# dollar — the quote PDF, the emailed quote and the public rate card.
CURRENCY_CODE = env('CURRENCY_CODE')
CURRENCY_NAME = env('CURRENCY_NAME')
# Not env-driven: django-environ treats a leading "$" as a variable reference
# and recurses trying to expand it. The symbol is a property of the currency,
# not of the deployment, so it is fixed here.
CURRENCY_SYMBOL = '$'

# Launch promotion marquee on the homepage hero. A launch offer is temporary by
# definition, so both the copy and the on/off switch live here rather than in
# the template — retiring it after the 20th sale needs no code change.
LAUNCH_PROMO_ENABLED = env('LAUNCH_PROMO_ENABLED')
LAUNCH_PROMO_TEXT = env('LAUNCH_PROMO_TEXT')

# White Sunday announcement bar across the top of every page. It works out the
# date itself (the second Sunday of October) and only shows in the weeks
# leading up to it, so it needs no yearly edit; this switches it off entirely.
WHITE_SUNDAY_BANNER = env('WHITE_SUNDAY_BANNER')

# Scroll-driven WebGL layer on the homepage. Off by default; set
# ENABLE_3D_HERO=True to bring it back. The scene, its loader and the static
# fallback illustration all remain in the codebase either way.
ENABLE_3D_HERO = env('ENABLE_3D_HERO')

# Google Analytics, for visitor numbers. Not a secret: it is in the page source.
# On by default only on App Service, so local browsing is never counted. Set it
# to an empty string to switch analytics off. Which pages are measured is
# decided in main/context_processors.py.
GA_MEASUREMENT_ID = env('GA_MEASUREMENT_ID')

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
}

# Deliberately outside the `not DEBUG` block below. The host terminates TLS and
# forwards to gunicorn over plain HTTP, so without this Django believes every
# request is insecure. It then derives the request's "good origin" as
# http://<host> and rejects the browser's https:// Origin header, which surfaces
# as "Origin checking failed — https://… does not match any trusted origins" on
# every form POST. Tying that to DEBUG meant one unset environment variable
# broke every form on the site, which is too sharp an edge to leave in place.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# --- Uploads -----------------------------------------------------------------
#: Largest artwork file a customer may upload (see main/uploads.py).
MAX_ARTWORK_UPLOAD_BYTES = 25 * 1024 * 1024

# --- Sessions and cookies ----------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
#: Seconds without activity before a signed-in person is signed out. Closing
#: the last tab or the browser signs them out too: see main/sessions.py.
SESSION_IDLE_TIMEOUT = env('SESSION_IDLE_TIMEOUT')
# This is for visitors who are not signed in, whose session holds the quote
# they are building (Django's default is also two weeks, but stated here so it
# is a decision, not an accident).
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14

# --- Response headers --------------------------------------------------------
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

# --- Sign-in and form throttling (main/throttle.py) --------------------------
#: Failed sign-ins allowed per account, and per client address, in the window.
LOGIN_FAILURES_PER_ACCOUNT = 10
LOGIN_FAILURES_PER_ADDRESS = 30
LOGIN_FAILURE_WINDOW = 15 * 60

if not DEBUG:  # pragma: no cover - production hardening
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
