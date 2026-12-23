from django.conf import settings
from django.db import models


class TwoFactor(models.Model):
    """Two-step sign-in for one person. The row exists only once a code from the phone was confirmed."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='two_factor')
    secret = models.CharField(max_length=64)
    last_step = models.BigIntegerField(default=0, help_text='30-second step of the last code used, so no code works twice')
    recovery = models.JSONField(default=list, help_text='SHA-256 of the recovery codes not used yet')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.user}'


class Attempts(models.Model):
    """Sign-in attempts per account, device or address. In the database, so all server processes share the count."""
    key = models.CharField(max_length=64, primary_key=True, help_text='SHA-256 of what is counted')
    count = models.PositiveIntegerField(default=0)
    since = models.DateTimeField(db_index=True)
