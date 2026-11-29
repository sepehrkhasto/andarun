import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")



def env_bool(name, default=False):

    raw = os.environ.get(name)
    if raw is None:
        return default

    return raw.strip().lower() in ("1", "true", "yes")


def env_list(name):
    raw = os.environ.get(name, "")

    return [item.strip() for item in raw.split(",") if item.strip()]


SECRET_KEY = os.environ["SECRET_KEY"]

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env_bool("DEBUG", default=False)


ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")

# Fail closed: refuse to start in production with a weak setup.
if not DEBUG:
    if len(SECRET_KEY) < 50 or SECRET_KEY.startswith("change-me"):
        raise ImproperlyConfigured("SECRET_KEY must be a random value of at least 50 characters.")
    if not ALLOWED_HOSTS:
        raise ImproperlyConfigured("ALLOWED_HOSTS must be set when DEBUG is off.")


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'accounts',
    'chat',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'config.middleware.PrivacyHeadersMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / "templates"],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
        'OPTIONS': {
            # secure_delete: overwrite deleted rows with zeros, so deleted
            # messages cannot be recovered from the database file
            # temp_store and cache_size keep sorting and hot pages in memory
            'init_command': (
                'PRAGMA secure_delete = ON;'
                'PRAGMA temp_store = MEMORY;'
                'PRAGMA cache_size = -8000;'
            ),
            # take the write lock at the start of a transaction, which
            # avoids "database is locked" errors when two people post at once
            'transaction_mode': 'IMMEDIATE',
            'timeout': 20,
        },
        # keep the connection open between requests instead of reopening
        # the file (and re-running the PRAGMAs) every time
        'CONN_MAX_AGE': 300,
        'CONN_HEALTH_CHECKS': True,
    }
}


# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators

# The group chose to allow short account passwords. The account password
# only logs you in; reading messages needs the separate room password.
# Online guessing is held back by the rate limits in accounts/views.py.
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 4},
    },
]


# Argon2id for account passwords (winner of the Password Hashing
# Competition). Older PBKDF2 hashes are upgraded at the next login.
PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.Argon2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2PasswordHasher',
]


# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = 'fa'

TIME_ZONE = "Asia/Tehran"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.1/howto/static-files/



# Email: none. The app never sends mail (no email addresses are stored).

AUTH_USER_MODEL = "accounts.User"

# the whole app is one room for a small group of friends
ROOM_MAX_MEMBERS = 8

# Default message retention for a new room, in days (None keeps them
# forever). The room owner changes it later from the chat.
MESSAGE_RETENTION_DAYS = 7
MAX_ROOMS = 20

# Largest padded plaintext the server accepts, in bytes.
MESSAGE_MAX_BYTES = 4096

# Lowest PBKDF2-SHA256 iteration count accepted for the room password
# (OWASP Password Storage Cheat Sheet recommends 600,000).
PBKDF2_MIN_ITERATIONS = 600_000

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "chat:room"
LOGOUT_REDIRECT_URL = "accounts:login"

STATIC_URL = "static/"


STATICFILES_DIRS = [BASE_DIR / "static"]

STATIC_ROOT = BASE_DIR / "staticfiles"

# collectstatic adds a content hash to every file name (style.3f2a9c1d.css),
# so browsers can cache static files for a year and still get new versions
# at once. Files not in the manifest (e.g. in tests) fall back to plain names.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "config.storage.HashedStaticStorage"},
}


# ---------------------------------------------------------------------------
# Security hardening
# https://docs.djangoproject.com/en/6.1/topics/security/
# ---------------------------------------------------------------------------

ADMIN_URL = os.environ.get("ADMIN_URL", "admin/").strip("/") + "/"

# Header with the real client address; on PythonAnywhere: HTTP_X_REAL_IP.
# Leave empty when nothing sits in front of Django.
CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "")

# Small requests only: the largest legitimate body is one encrypted message.
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 100

# Cookies: never readable by JavaScript, never sent to other sites.
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 3 * 24 * 60 * 60       # log in again after 3 days
CSRF_COOKIE_HTTPONLY = True                 # the page reads the token from a <meta> tag
CSRF_COOKIE_SAMESITE = "Strict"
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
if not DEBUG:
    # __Host- cookies must be Secure, for this exact host, with Path=/
    SESSION_COOKIE_NAME = "__Host-sessionid"
    CSRF_COOKIE_NAME = "__Host-csrftoken"

# HTTPS. On PythonAnywhere turn on "Force HTTPS" in the Web tab and set
# BEHIND_HTTPS_PROXY=True so Django knows the original request was HTTPS.
if env_bool("BEHIND_HTTPS_PROXY", default=False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", default=False)
SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "0" if DEBUG else "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = False

SILENCED_SYSTEM_CHECKS = [
    # a subdomain of pythonanywhere.com cannot join the HSTS preload list
    "security.W021",
]
if env_bool("BEHIND_HTTPS_PROXY", default=False):
    # the host's own "Force HTTPS" switch redirects before Django runs
    SILENCED_SYSTEM_CHECKS.append("security.W008")

SECURE_CONTENT_TYPE_NOSNIFF = True
# same-origin: other sites never see our addresses. ("no-referrer" would be
# stricter, but then browsers send "Origin: null" on our own forms and
# Django's CSRF check rightly refuses them.)
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

# Content Security Policy: only files from this site may load or run.
# No inline scripts, no outside fonts, CDNs or trackers.
SECURE_CSP = {
    "default-src": [CSP.NONE],
    "script-src": [CSP.SELF],
    "style-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "font-src": [CSP.SELF],
    "connect-src": [CSP.SELF],
    "form-action": [CSP.SELF],
    "manifest-src": [CSP.SELF],
    "worker-src": [CSP.SELF],
    "base-uri": [CSP.NONE],
    "frame-ancestors": [CSP.NONE],
}

# Security log. On PythonAnywhere it appears in the web app's error log.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "loggers": {
        "andarun.security": {"handlers": ["console"], "level": "INFO"},
        "django.security": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
