"""Limits on guessing passwords and codes, and the cookie of a browser that has signed in before.

Each attempt is counted before the password is checked, so many guesses at the same moment can't slip through.
The account is what is protected: changing address doesn't give more guesses. A browser that has signed in to
the account before has its own count, so a stranger who keeps guessing can't keep the real person out."""
import datetime
import hashlib
import os
import secrets

from django.conf import settings
from django.core import signing
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import Attempts

WINDOW = datetime.timedelta(minutes=15)
ACCOUNT_LIMIT = 5
ADDRESS_LIMIT = 30
COOKIE = 'ms_device'
COOKIE_AGE = 60 * 60 * 24 * 30


def _key(what):
    return hashlib.sha256(what.encode()).hexdigest()


def attempt(what, limit):
    """Count one attempt. Returns (allowed, is this the one that locked it)."""
    now, key = timezone.now(), _key(what)
    Attempts.objects.get_or_create(key=key, defaults={'since': now})
    Attempts.objects.filter(key=key, since__lt=now - WINDOW).update(count=0, since=now)
    Attempts.objects.filter(key=key).update(count=F('count') + 1)
    count = Attempts.objects.filter(key=key).values_list('count', flat=True).first() or 1
    return count <= limit, count == limit + 1


def clear(what):
    Attempts.objects.filter(key=_key(what)).delete()


def forgive(what):
    """Take back one attempt (a correct sign-in doesn't use up the address's attempts)."""
    Attempts.objects.filter(key=_key(what), count__gt=0).update(count=F('count') - 1)


def clean_up():
    Attempts.objects.filter(since__lt=timezone.now() - datetime.timedelta(days=1)).delete()


def address(request):
    if os.environ.get('RENDER'):
        # Set by Cloudflare, which is in front of Render. X-Forwarded-For can be written by the visitor.
        real = request.META.get('HTTP_CF_CONNECTING_IP') or request.META.get('HTTP_TRUE_CLIENT_IP')
        if real:
            return real[:60]
    return request.META.get('REMOTE_ADDR', 'unknown')


def _binding(user):
    """Changes with the password and the two-step secret, so changing either makes old cookies useless."""
    two = getattr(user, 'two_factor', None)
    return salted_hmac('accounts.device', f'{user.pk}|{user.password}|{two.secret if two else ""}',
                       algorithm='sha256').hexdigest()


def device(request, user):
    """{'id', 'trusted'} when this browser has signed in to the account in the last 30 days, else None."""
    try:
        data = signing.loads(request.COOKIES.get(COOKIE, ''), salt=COOKIE, max_age=COOKIE_AGE)
        if constant_time_compare(data['b'], _binding(user)):
            return {'id': data['id'], 'trusted': data['t']}
    except (signing.BadSignature, KeyError, TypeError):
        pass
    return None


def remember(response, user, trusted):
    value = signing.dumps({'b': _binding(user), 'id': secrets.token_hex(8), 't': bool(trusted)}, salt=COOKIE)
    response.set_cookie(COOKIE, value, max_age=COOKIE_AGE, httponly=True, samesite='Lax',
                        secure=settings.SESSION_COOKIE_SECURE)
