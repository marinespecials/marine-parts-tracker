"""
Django settings for core project.
"""
from pathlib import Path
import os
import secrets

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Local secrets (e.g. the myDATA API codes) can live in a .env file next to manage.py. Git ignores it.
# Values already set in the environment (Render's Environment settings) win.
_env_file = BASE_DIR / '.env'
if _env_file.exists():
    for _line in _env_file.read_text(encoding='utf-8-sig').splitlines():
        if '=' in _line and not _line.lstrip().startswith('#'):
            _k, _v = _line.split('=', 1)
            os.environ.setdefault(_k.strip(), _v.strip())

# Signs sessions and cookies: whoever knows it can sign in as anyone. It never belongs in the code.
SECRET_KEY = os.environ.get('SECRET_KEY', '')
if not SECRET_KEY:
    if os.environ.get('RENDER') or os.environ.get('DATABASE_URL'):
        raise ImproperlyConfigured('Set SECRET_KEY to a long random text in the Environment settings of the server.')
    # On your own computer: a random key, made once and kept in a file that Git ignores.
    _key_file = BASE_DIR / '.secret_key'
    if not _key_file.exists():
        _key_file.write_text(secrets.token_urlsafe(50), encoding='utf-8')
    SECRET_KEY = _key_file.read_text(encoding='utf-8').strip()

# SECURITY WARNING: don't run with debug turned on in production!
# start_server.bat sets DEBUG=True locally. On Render it is always off: the debug error page
# would show every visitor the settings, including the database password.
DEBUG = os.environ.get('DEBUG', 'False') == 'True' and not os.environ.get('RENDER')

ALLOWED_HOSTS = ['localhost', '127.0.0.1', '192.168.1.144', 'marine-specials-tracker.onrender.com']
# Add more hosts without editing code: set ALLOWED_HOSTS_EXTRA="host1,host2"
ALLOWED_HOSTS += [h.strip() for h in os.environ.get('ALLOWED_HOSTS_EXTRA', '').split(',') if h.strip()]

# Application definition - Consolidated into one clean list!
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'accounts',  # sign-in, two-step codes
    'tracker',
    'finance', # Your new app is officially registered here
    'books',  # Έσοδα-Έξοδα (income / expenses books)
    'jobs',  # engineer's jobs calendar and voice notes
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',  # Greek / English switch
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.middleware.LoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'accounts.middleware.RequireTwoStepMiddleware',
    'core.middleware.RoleAccessMiddleware',  # after messages: it shows a notice
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'core.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.nav_counts',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'

# Database Setup: Smartly handles Local vs Cloud without warnings
DATABASE_URL = os.environ.get('DATABASE_URL')

if DATABASE_URL:
    # We are on Render! Use the live PostgreSQL database
    DATABASES = {
        'default': dj_database_url.config(
            default=DATABASE_URL,
            conn_max_age=0,             # FIX: Disable connection pooling
            conn_health_checks=True,    # FIX: Ensure connection is alive before using
            ssl_require=True
        )
    }
else:
    # We are on your local computer! Use a simple SQLite database
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 12}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Greek by default; each person can switch to English from the sidebar (remembered in a cookie).
LANGUAGE_CODE = 'el'
LANGUAGES = [('el', 'Ελληνικά'), ('en', 'English')]
LOCALE_PATHS = [BASE_DIR / 'locale']
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
TIME_ZONE = 'Europe/Athens'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']  # app.css / app.js (the design system)
# Django 5.1+ removed STATICFILES_STORAGE; STORAGES is the replacement.
# On Render, files get hashed names + gzip so browsers can cache them forever.
# Locally (and in tests) plain storage is used so no collectstatic step is needed.
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    # Plain storage + WhiteNoise finders: app.css / app.js are served straight from static/,
    # so the site keeps its styling even if the Render build skips `collectstatic`.
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
WHITENOISE_USE_FINDERS = True
WHITENOISE_MAX_AGE = 300  # browsers re-check design files every 5 min, so updates show up quickly

# Media files (QR Codes, PDF Invoices)
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'


# Errors go to the console, so they appear in Render → Logs (DEBUG stays off).
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'loggers': {
        'django.request': {'handlers': ['console'], 'level': 'ERROR', 'propagate': False},
        'tracker': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}

# --- Authentication -------------------------------------------------------
REQUIRE_LOGIN = os.environ.get('REQUIRE_LOGIN', 'True') == 'True'
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'app_hub'
LOGOUT_REDIRECT_URL = 'login'
SESSION_COOKIE_AGE = 60 * 60 * 12  # signed out after 12 hours without using the site
SESSION_SAVE_EVERY_REQUEST = True  # each page opened starts the 12 hours again
# True: nobody gets in without two-step sign-in (those who don't have it yet are taken to set it up).
REQUIRE_2FA = os.environ.get('REQUIRE_2FA', 'False') == 'True'

# --- Production hardening (Render sets RENDER=true) -----------------------
# Keyed on RENDER, not DEBUG, so the plain-http LAN setup keeps working.
if os.environ.get('RENDER'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    CSRF_TRUSTED_ORIGINS = ['https://marine-specials-tracker.onrender.com']
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30  # browsers insist on https for 30 days
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False

# Always-on hardening
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
# What pages may load and where they may send data. Text that sneaks into a page can't send data to other sites.
SECURE_CSP = {
    'default-src': [CSP.SELF],
    'script-src': [CSP.SELF, CSP.UNSAFE_INLINE, 'https://cdn.jsdelivr.net/npm/chart.js@4.4.1/'],
    'style-src': [CSP.SELF, CSP.UNSAFE_INLINE, 'https://fonts.googleapis.com'],
    'font-src': [CSP.SELF, 'https://fonts.gstatic.com'],
    'img-src': [CSP.SELF, 'data:'],
    'connect-src': [CSP.SELF],
    'object-src': [CSP.NONE],
    'base-uri': [CSP.NONE],
    'form-action': [CSP.SELF],
    'frame-ancestors': [CSP.NONE],
}

# myDATA (AADE) API codes, one pair per business: MYDATA_<NAME>_USER and MYDATA_<NAME>_KEY, where <NAME> is the
# book's short name in Latin capitals (Θανάσης -> THANASIS, Σπύρος -> SPYROS). See books/mydata.py.
MYDATA_ACCOUNTS = {
    _k[len('MYDATA_'):-len('_USER')]: (_v, os.environ.get(_k[:-len('_USER')] + '_KEY', ''))
    for _k, _v in os.environ.items() if _k.startswith('MYDATA_') and _k.endswith('_USER') and _v
}
MYDATA_URL = os.environ.get('MYDATA_URL', 'https://mydatapi.aade.gr/myDATA/')
