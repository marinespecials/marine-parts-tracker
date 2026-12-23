"""Codes of authenticator apps (RFC 6238: SHA-1, 6 digits, 30 seconds) and recovery codes."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from django.db import transaction

from .models import TwoFactor

STEP = 30
ISSUER = 'Marine Specials'
N_RECOVERY = 8


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def uri(secret, username):
    return f'otpauth://totp/{quote(ISSUER)}:{quote(username)}?secret={secret}&issuer={quote(ISSUER)}'


def code_at(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    start = digest[-1] & 15
    return f'{(int.from_bytes(digest[start:start + 4], "big") & 0x7fffffff) % 1000000:06d}'


def matching_step(secret, code, after=0):
    """The step a code belongs to (now, or 30 s either side for clocks that differ), or None."""
    code = ''.join(code.split())
    if len(code) != 6 or not (code.isascii() and code.isdigit()):
        return None
    now = int(time.time()) // STEP
    for step in (now, now - 1, now + 1):
        if step > after and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def _hash(code):
    return hashlib.sha256(''.join(c for c in code.upper() if c.isalnum()).encode()).hexdigest()


def new_recovery_codes():
    """(codes to show once, hashes to keep). 80 random bits each."""
    raw = [base64.b32encode(secrets.token_bytes(10)).decode() for _i in range(N_RECOVERY)]
    return ['-'.join(r[i:i + 4] for i in range(0, 16, 4)) for r in raw], [_hash(r) for r in raw]


def use_code(user, code):
    """Check a phone or recovery code and use it up. Returns 'phone', 'recovery' or None."""
    with transaction.atomic():
        two = TwoFactor.objects.select_for_update().filter(user=user).first()
        if not two:
            return None
        step = matching_step(two.secret, code, two.last_step)
        if step:
            # the condition in the query makes sure that one code never works twice, even at the same moment
            return 'phone' if TwoFactor.objects.filter(pk=two.pk, last_step__lt=step).update(last_step=step) else None
        hashed = _hash(code)
        if hashed in two.recovery:
            two.recovery = [h for h in two.recovery if h != hashed]
            two.save(update_fields=['recovery'])
            return 'recovery'
    return None
