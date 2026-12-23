"""Sign-in in one or two steps, and the page where each person turns two-step sign-in on or off."""
import time

import segno
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from tracker.models import ActivityLog
from tracker.stock import log_activity

from . import guard, totp
from .models import TwoFactor

PENDING = 'two_step_pending'
NEW_SECRET = 'two_step_new'
PENDING_SECONDS = 5 * 60


def _log(user, action):
    ActivityLog.objects.create(user=user, action=action, target=user.get_username()[:255])


def _finish(request, user, next_url, trust=None):
    """Sign the person in. trust: None leaves the browser's cookie as it is."""
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    _log(user, 'signed_in')
    response = redirect(next_url)
    if trust is not None:
        guard.remember(response, user, trust)
    return response


class SignIn(LoginView):
    template_name = 'auth/login.html'

    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        name = request.POST.get('username', '').strip()
        user = get_user_model().objects.select_related('two_factor').filter(username=name).first()
        device = guard.device(request, user) if user else None
        self.account = f"device:{device['id']}" if device else f'account:{name.lower()}'
        self.address = f'address:{guard.address(request)}'
        account_ok, just_locked = guard.attempt(self.account, guard.ACCOUNT_LIMIT)
        address_ok, _x = guard.attempt(self.address, guard.ADDRESS_LIMIT)
        if just_locked and user:
            _log(user, 'sign_in_locked')
        if not (account_ok and address_ok):
            return render(request, self.template_name, {'locked': True, 'next': request.POST.get('next', '')}, status=429)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        user, request = form.get_user(), self.request
        guard.clear(self.account)
        guard.forgive(self.address)
        guard.clean_up()
        device = guard.device(request, user)
        if TwoFactor.objects.filter(user=user).exists() and not (device and device['trusted']):
            request.session[PENDING] = {'user': user.pk, 'hash': user.get_session_auth_hash(), 'at': int(time.time()),
                                        'next': self.get_success_url()}
            return redirect('sign_in_code')
        return _finish(request, user, self.get_success_url(), trust=None if device else False)


@never_cache
def sign_in_code(request):
    """Second step: the code from the phone, or a recovery code."""
    pending = request.session.get(PENDING) or {}
    user = get_user_model().objects.filter(pk=pending.get('user'), is_active=True).first()
    if not user or user.get_session_auth_hash() != pending['hash'] or time.time() - pending['at'] > PENDING_SECONDS:
        request.session.pop(PENDING, None)
        return redirect('login')
    context = {}
    if request.method == 'POST':
        allowed, just_locked = guard.attempt(f'code:{user.pk}', guard.ACCOUNT_LIMIT)
        if just_locked:
            _log(user, 'sign_in_locked')
        used = allowed and totp.use_code(user, request.POST.get('code', ''))
        if used:
            guard.clear(f'code:{user.pk}')
            del request.session[PENDING]
            response = _finish(request, user, pending['next'], trust=request.POST.get('remember') == '1')
            if used == 'recovery':
                left = len(TwoFactor.objects.get(user=user).recovery)
                messages.warning(request, _('You used a recovery code; %(n)s are left. You can make new ones under '
                                            '“Two-step sign-in”.') % {'n': left})
            return response
        context = {'locked': not allowed, 'wrong': allowed}
    return render(request, 'auth/code.html', context, status=429 if context.get('locked') else 200)


def _password_ok(request):
    allowed, _x = guard.attempt(f'confirm:{request.user.pk}', guard.ACCOUNT_LIMIT)
    if allowed and request.user.check_password(request.POST.get('password', '')):
        guard.clear(f'confirm:{request.user.pk}')
        return True
    messages.error(request, _('Wrong password.') if allowed else _('Too many wrong attempts. Wait 15 minutes and try again.'))
    return False


@sensitive_post_parameters('password')
@never_cache
def two_step(request):
    """Turn two-step sign-in on or off, or make new recovery codes. Each change needs the password."""
    user = request.user
    two = TwoFactor.objects.filter(user=user).first()
    if request.method == 'POST':
        action = request.POST.get('action')
        secret = request.session.get(NEW_SECRET)
        if action == 'on' and not two and secret:
            step = totp.matching_step(secret, request.POST.get('code', ''))
            if not step:
                messages.error(request, _('That code is not right. Type the code the app shows now.'))
            elif _password_ok(request):
                codes, hashes = totp.new_recovery_codes()
                TwoFactor.objects.create(user=user, secret=secret, last_step=step, recovery=hashes)
                del request.session[NEW_SECRET]
                log_activity(request, 'two_step_on', user.get_username())
                return render(request, 'accounts/recovery_codes.html', {'codes': codes, 'first_time': True})
        elif action == 'codes' and two and _password_ok(request):
            codes, two.recovery = totp.new_recovery_codes()
            two.save(update_fields=['recovery'])
            log_activity(request, 'two_step_codes', user.get_username())
            return render(request, 'accounts/recovery_codes.html', {'codes': codes})
        elif action == 'off' and two and _password_ok(request):
            two.delete()
            log_activity(request, 'two_step_off', user.get_username())
            messages.success(request, _('Two-step sign-in is off.'))
        return redirect('two_step')
    context = {'two': two}
    if not two:
        secret = request.session.setdefault(NEW_SECRET, totp.new_secret())
        qr = segno.make(totp.uri(secret, user.get_username()), error='m')
        context |= {'qr': mark_safe(qr.svg_inline(scale=5, border=2, dark='#000', light='#fff')),
                    'secret': ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))}
    return render(request, 'accounts/two_step.html', context)
