from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _

from .models import TwoFactor


class RequireTwoStepMiddleware:
    """With REQUIRE_2FA=True, nobody gets further than the set-up page until two-step sign-in is on."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.REQUIRE_2FA and request.user.is_authenticated:
            page = reverse('two_step')
            allowed = request.path.startswith((page, '/logout/', '/i18n/', '/static/', '/healthz/'))
            if not allowed and not TwoFactor.objects.filter(user=request.user).exists():
                messages.info(request, _('Turn on two-step sign-in to continue.'))
                return redirect(page)
        return self.get_response(request)
