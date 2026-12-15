import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def _environment_bool(name, default):
    value = os.getenv(name)
    if value is None:
        return default

    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"{name} must be set to a boolean value.")


DJANGO_ENV = os.getenv("DJANGO_ENV", "development").strip().lower()
if DJANGO_ENV not in {"development", "production"}:
    raise ImproperlyConfigured("DJANGO_ENV must be 'development' or 'production'.")

IS_PRODUCTION = DJANGO_ENV == "production"

if IS_PRODUCTION:
    SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "").strip()
    if not SECRET_KEY:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be configured in production."
        )
    DEBUG = False
else:
    SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "").strip()
    SECRET_KEY = SECRET_KEY or "django-insecure-dev-key-change-me"
    DEBUG = _environment_bool("DJANGO_DEBUG", True)

_allowed_hosts_value = os.getenv("DJANGO_ALLOWED_HOSTS")
if IS_PRODUCTION and (
    not _allowed_hosts_value or not _allowed_hosts_value.strip()
):
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must list at least one production host."
    )
if _allowed_hosts_value is None:
    _allowed_hosts_value = "127.0.0.1,localhost"

_configured_hosts = [
    host.strip()
    for host in _allowed_hosts_value.split(",")
    if host.strip()
]
if IS_PRODUCTION:
    if not _configured_hosts:
        raise ImproperlyConfigured(
            "DJANGO_ALLOWED_HOSTS must list at least one production host."
        )
    if "*" in _configured_hosts:
        raise ImproperlyConfigured(
            "DJANGO_ALLOWED_HOSTS must not contain '*' in production."
        )
ALLOWED_HOSTS = _configured_hosts

# E-mail: the login codes of the mandatory double authentication (users.securite).
# Login code by e-mail (two-step login).  On a development machine it may be
# switched off with M2_DOUBLE_AUTH=0 in .env, to test the screens; production
# always requires it (see users.securite.double_auth_active).
M2_DOUBLE_AUTH = True if IS_PRODUCTION else _environment_bool("M2_DOUBLE_AUTH", True)

EMAIL_HOST = os.getenv("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_USE_TLS = True
EMAIL_TIMEOUT = 15
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER) or "Venus M2 <venus@localhost>"
if EMAIL_HOST_USER and EMAIL_HOST_PASSWORD:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
elif IS_PRODUCTION:
    # Without e-mail nobody could receive a login code: refuse to start.
    raise ImproperlyConfigured(
        "EMAIL_HOST_USER and EMAIL_HOST_PASSWORD must be configured in production "
        "(login codes of the double authentication are sent by e-mail)."
    )
else:
    # Development: the codes are printed in the server console.
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'users',
    'chat',
    'knowledge',
    'direction',
    'taches',
]

AUTH_USER_MODEL = 'users.User'

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'Venus_project.securite.EntetesSecuriteMiddleware',
    'Venus_project.securite.DureeSessionMiddleware',
]
if IS_PRODUCTION:
    # With DEBUG off Django no longer serves CSS/JS: WhiteNoise serves the
    # collected files (STATIC_ROOT) from the application server itself.
    MIDDLEWARE.insert(1, 'whitenoise.middleware.WhiteNoiseMiddleware')

AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
]

ROOT_URLCONF = 'Venus_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.template.context_processors.csrf',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'direction.context_processors.roles',
                'Venus_project.context_processors.statiques',
                'Venus_project.context_processors.navigation',
                'chat.context_processors.conversations_recentes',
            ],
        },
    },
]

WSGI_APPLICATION = 'Venus_project.wsgi.application'

# Database
# https://docs.djangoproject.com/en/5.0/ref/settings/#databases

# SQLite reste le backend par defaut. PostgreSQL est explicite.
_database_engine = os.environ.get("DJANGO_DB_ENGINE", "sqlite").strip().lower()
if _database_engine in ("sqlite", "django.db.backends.sqlite3"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
elif _database_engine in ("postgres", "postgresql", "django.db.backends.postgresql"):
    # DJANGO_DB_PASSWORD is optional: when it is absent, libpq reads the
    # password from the PostgreSQL password file (PGPASSFILE, or
    # %APPDATA%\postgresql\pgpass.conf on Windows), so it never has to be
    # written in .env.
    _database_required = ("DJANGO_DB_NAME", "DJANGO_DB_USER")
    _database_missing = [name for name in _database_required if not os.environ.get(name)]
    if _database_missing:
        raise ImproperlyConfigured(
            "PostgreSQL requires these environment variables: "
            + ", ".join(_database_missing)
        )
    _database_port = os.environ.get("DJANGO_DB_PORT", "5432")
    try:
        _database_conn_max_age = int(os.environ.get("DJANGO_DB_CONN_MAX_AGE", "60"))
    except ValueError as exc:
        raise ImproperlyConfigured("DJANGO_DB_CONN_MAX_AGE must be an integer (seconds).") from exc
    if _database_conn_max_age < 0:
        raise ImproperlyConfigured("DJANGO_DB_CONN_MAX_AGE must be zero or positive.")
    if not _database_port.isdigit() or not 1 <= int(_database_port) <= 65535:
        raise ImproperlyConfigured("DJANGO_DB_PORT must be between 1 and 65535.")
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["DJANGO_DB_NAME"],
            "USER": os.environ["DJANGO_DB_USER"],
            "PASSWORD": os.environ.get("DJANGO_DB_PASSWORD", ""),
            "HOST": os.environ.get("DJANGO_DB_HOST") or "127.0.0.1",
            "PORT": _database_port,
            "OPTIONS": {"connect_timeout": 5},
            # Opening a PostgreSQL connection costs about 35 ms here, more
            # than rendering most pages: keep it open between requests and
            # check it is still usable before reusing it.
            "CONN_MAX_AGE": _database_conn_max_age,
            "CONN_HEALTH_CHECKS": True,
        }
    }
else:
    raise ImproperlyConfigured(
        "Unsupported DJANGO_DB_ENGINE; use sqlite or postgresql."
    )

if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    _test_settings = DATABASES["default"].get("TEST", {})
    _source_database_name = DATABASES["default"]["NAME"]
    _configured_test_name = _test_settings.get("NAME")
    # Match Django's PostgreSQL convention when TEST.NAME is empty or absent.
    _test_database_name = (
        _configured_test_name or f"test_{_source_database_name}"
    )

    _environment_template = os.getenv(
        "M2_TEST_DATABASE_TEMPLATE", ""
    ).strip()
    _has_explicit_template = "TEMPLATE" in _test_settings
    _configured_template = _test_settings.get("TEMPLATE")

    if (
        _has_explicit_template
        and _environment_template
        and _configured_template != _environment_template
    ):
        raise ImproperlyConfigured(
            "M2_TEST_DATABASE_TEMPLATE conflicts with "
            "DATABASES['default']['TEST']['TEMPLATE']; configure one value "
            "or make both values identical."
        )

    if _environment_template and not _has_explicit_template:
        DATABASES["default"].setdefault("TEST", {})["TEMPLATE"] = (
            _environment_template
        )
        _effective_template_name = _environment_template
    elif _has_explicit_template:
        _effective_template_name = _configured_template or "template1"
    else:
        # With no TEMPLATE clause, PostgreSQL uses template1 by default.
        _effective_template_name = _environment_template or "template1"

    if _test_database_name == _source_database_name:
        raise ImproperlyConfigured(
            "The effective PostgreSQL test database name must differ from "
            "the source database name."
        )
    if _effective_template_name == _source_database_name:
        raise ImproperlyConfigured(
            "The PostgreSQL test database template must differ from the "
            "source database name."
        )
    if _effective_template_name == _test_database_name:
        raise ImproperlyConfigured(
            "The PostgreSQL test database template must differ from the "
            "effective test database name."
        )

# Password validation
# https://docs.djangoproject.com/en/5.0/ref/settings/#auth-password-validators

# Argon2id first (OWASP password storage); older hashes stay readable and are
# upgraded to Argon2 at the next login.
PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.Argon2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher',
    'django.contrib.auth.hashers.ScryptPasswordHasher',
]

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {
            # OWASP ASVS 2.1.1: at least 12 characters.
            'min_length': 12,
        }
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
# https://docs.djangoproject.com/en/5.0/topics/i18n/

# Assistant (15/12/2026): remembered answers to the first question of a
# conversation (seconds, 0 = off), answers written at the same time, and the
# waiting line of the live answers (seconds between two notices, maximum wait).
M2_CACHE_REPONSES_SECONDES = int(os.getenv("M2_CACHE_REPONSES_SECONDES", "86400"))
if sys.argv[1:2] == ["test"]:
    # Tests must not reuse an answer remembered by another test; the tests of
    # the memory switch it on themselves.
    M2_CACHE_REPONSES_SECONDES = 0
M2_GENERATIONS_SIMULTANEES = int(os.getenv("M2_GENERATIONS_SIMULTANEES", "1"))
# Passages read by the model before answering: on a processor, the time before
# the first word grows with them.  Kaggle, 15/12/2026, 13 questions: 5 passages
# 36 s on average, 3 passages 24 s, 2 passages 16 s, same answers right (12/13).
# 3 keeps room for questions whose answer is spread over several passages.
M2_RAG_NOMBRE_PASSAGES = int(os.getenv("M2_RAG_NOMBRE_PASSAGES", "3"))
M2_RAG_CONTEXTE_MAX_CARACTERES = int(os.getenv("M2_RAG_CONTEXTE_MAX_CARACTERES", "12000"))
M2_ATTENTE_INTERVALLE_SECONDES = 1.0
M2_ATTENTE_MAX_SECONDES = 300

# Forgotten password: the e-mailed link is valid one hour (and only once).
PASSWORD_RESET_TIMEOUT = 3600

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True

# Configuration pour les traductions
LANGUAGES = [
    ('en', 'English'),
    ('fr', 'French'),
]
# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.0/howto/static-files/

STATIC_URL = '/static/'

STATICFILES_DIRS = [os.path.join(BASE_DIR, "static")]

STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')

# Default primary key field type
# https://docs.djangoproject.com/en/5.0/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Cookie Secure is enabled for production deployments, which must use HTTPS.
SESSION_COOKIE_SECURE = IS_PRODUCTION
SESSION_EXPIRE_AT_BROWSER_CLOSE = True  # Expirer la session lorsque l'utilisateur ferme le navigateur
CSRF_COOKIE_SECURE = IS_PRODUCTION
SESSION_COOKIE_HTTPONLY = True
# Idle timeout of 30 minutes, renewed by every request (OWASP: 15-30 min for
# ordinary applications); absolute limit in Venus_project.securite.
SESSION_COOKIE_AGE = 30 * 60
SESSION_SAVE_EVERY_REQUEST = True
M2_DUREE_MAX_SESSION_HEURES = 8
# The pages read the CSRF token from the form, never from the cookie.
CSRF_COOKIE_HTTPONLY = True

# Production is reached through the https tunnel only (cloudflared marks its
# requests with X-Forwarded-Proto, trusted by servir_production): anything
# arriving over plain http is redirected to https.
SECURE_SSL_REDIRECT = (
    _environment_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    if IS_PRODUCTION
    else False
)
if IS_PRODUCTION:
    try:
        SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
    except ValueError as exc:
        raise ImproperlyConfigured(
            "DJANGO_SECURE_HSTS_SECONDS must be a non-negative integer."
        ) from exc
    if SECURE_HSTS_SECONDS < 0:
        raise ImproperlyConfigured(
            "DJANGO_SECURE_HSTS_SECONDS must be a non-negative integer."
        )
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _environment_bool(
        "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", False
    )
    SECURE_HSTS_PRELOAD = _environment_bool("DJANGO_SECURE_HSTS_PRELOAD", False)
else:
    SECURE_HSTS_SECONDS = 0
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

LOGIN_URL = 'users:login'
LOGIN_REDIRECT_URL = 'chat:conversation'
LOGOUT_REDIRECT_URL = 'users:login'

M2_GENERATOR_BACKEND = os.getenv('M2_GENERATOR_BACKEND', 'stub').lower()
M2_MODEL_NAME = os.getenv('M2_MODEL_NAME', '')
M2_MODEL_PATH = os.getenv('M2_MODEL_PATH', '')
M2_MODEL_REVISION = os.getenv('M2_MODEL_REVISION', '').strip()
# Backend "llamacpp": local llama-server (8-bit Qwen2.5 GGUF), on this machine only.
M2_LLAMACPP_URL = os.getenv('M2_LLAMACPP_URL', 'http://127.0.0.1:8020').strip()
try:
    M2_LLAMACPP_TIMEOUT = float(os.getenv('M2_LLAMACPP_TIMEOUT', '90'))
except ValueError as exc:
    raise ImproperlyConfigured('M2_LLAMACPP_TIMEOUT must be a number of seconds.') from exc
M2_CONTEXT_MESSAGE_LIMIT = int(os.getenv('M2_CONTEXT_MESSAGE_LIMIT', '8'))


def _parse_chat_history_not_before(raw):
    """Parse M2_CHAT_HISTORY_NOT_BEFORE (R1, fail-closed).

    Chat messages created before this instant are never re-injected into the
    generator context: they may quote private documents that their recipient
    can no longer read since the confidentiality fix.  Nothing is deleted.
    The value must be an ISO 8601 datetime with an explicit UTC offset.
    Missing, empty, malformed or naive values are refused: there is no
    fallback that would re-enable the old history.
    """
    from django.utils.dateparse import parse_datetime

    if raw is None or not raw.strip():
        raise ImproperlyConfigured(
            "M2_CHAT_HISTORY_NOT_BEFORE must be set (ISO 8601 datetime with "
            "an explicit UTC offset, e.g. 2026-12-03T21:00:00+00:00)."
        )
    try:
        value = parse_datetime(raw.strip())
    except ValueError:
        value = None
    if value is None:
        raise ImproperlyConfigured(
            "M2_CHAT_HISTORY_NOT_BEFORE is not a valid ISO 8601 datetime."
        )
    if value.tzinfo is None or value.utcoffset() is None:
        raise ImproperlyConfigured(
            "M2_CHAT_HISTORY_NOT_BEFORE must include an explicit UTC offset."
        )
    return value


M2_CHAT_HISTORY_NOT_BEFORE = _parse_chat_history_not_before(
    os.getenv('M2_CHAT_HISTORY_NOT_BEFORE')
)
M2_GENERATOR_MAX_NEW_TOKENS = int(os.getenv('M2_GENERATOR_MAX_NEW_TOKENS', '256'))
if not 1 <= M2_GENERATOR_MAX_NEW_TOKENS <= 2048:
    raise ImproperlyConfigured('M2_GENERATOR_MAX_NEW_TOKENS must be between 1 and 2048.')
M2_GENERATOR_DEVICE = os.getenv('M2_GENERATOR_DEVICE', 'cpu').strip().lower()
M2_GENERATOR_DTYPE = os.getenv('M2_GENERATOR_DTYPE', 'auto').strip().lower()
M2_EMBEDDING_PROVIDER_DEFAULT = 'stub'
M2_EMBEDDING_PROVIDER = os.getenv(
    'M2_EMBEDDING_PROVIDER',
    M2_EMBEDDING_PROVIDER_DEFAULT,
).lower()
M2_EMBEDDING_DIMENSION = int(os.getenv('M2_EMBEDDING_DIMENSION', '8'))
M2_EMBEDDING_DEVICE = os.getenv('M2_EMBEDDING_DEVICE', 'cpu').lower()
M2_HF_HOME = os.getenv('M2_HF_HOME') or None
# Load the embedding model when the web server starts (knowledge.prechargement).
M2_PRECHARGER_EMBEDDINGS = os.getenv('M2_PRECHARGER_EMBEDDINGS', '').strip().lower() in ('1', 'true', 'oui', 'yes')
# Memory (MB) that must be available before loading the Qwen3 model
# (knowledge.memoire). Measured on 14/12/2026: loading takes about 2.8 GB of
# commit memory; 4300 keeps 1.5 GB for the rest of the machine. 0 disables it.
M2_MEMOIRE_MIN_CHARGEMENT_MO = int(os.getenv('M2_MEMOIRE_MIN_CHARGEMENT_MO', '4300'))
# Process the task queue in a thread of the web server (taches.integre).
M2_WORKER_INTEGRE = os.getenv('M2_WORKER_INTEGRE', '').strip().lower() in ('1', 'true', 'oui', 'yes')

_M2_EMBEDDING_BATCH_SIZE_MAX = 64
try:
    M2_EMBEDDING_BATCH_SIZE = int(os.getenv('M2_EMBEDDING_BATCH_SIZE', '1'))
except ValueError as exc:
    raise ImproperlyConfigured(
        'M2_EMBEDDING_BATCH_SIZE must be an integer between 1 and 64.'
    ) from exc
if not 1 <= M2_EMBEDDING_BATCH_SIZE <= _M2_EMBEDDING_BATCH_SIZE_MAX:
    raise ImproperlyConfigured(
        'M2_EMBEDDING_BATCH_SIZE must be an integer between 1 and 64.'
    )

# Logging: console only by default (no file is created implicitly).
# Policy: log identifiers, codes and exceptions; never the text of questions,
# answers, chunks or documents, nor document titles.
M2_LOG_LEVEL = os.getenv("M2_LOG_LEVEL", "INFO").strip().upper()
if M2_LOG_LEVEL not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
    raise ImproperlyConfigured(
        "M2_LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL."
    )
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "venus": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "venus",
        },
    },
    "root": {"handlers": ["console"], "level": "WARNING"},
    "loggers": {
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "chat": {"handlers": ["console"], "level": M2_LOG_LEVEL, "propagate": False},
        "knowledge": {"handlers": ["console"], "level": M2_LOG_LEVEL, "propagate": False},
        # Logins, locks and codes (never passwords nor codes themselves).
        "users": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
