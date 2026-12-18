"""The engineer's jobs: a calendar of work done or planned, the money around each job
(what the client owes, what the engineer is owed), bills he has to pay, and voice notes."""
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class Job(models.Model):
    SCHEDULED, DONE, CANCELLED = 'SCHEDULED', 'DONE', 'CANCELLED'
    STATUS_CHOICES = [(SCHEDULED, _('Scheduled')), (DONE, _('Done')), (CANCELLED, _('Cancelled'))]

    engineer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='jobs')
    date = models.DateField(db_index=True)
    time = models.TimeField(null=True, blank=True)
    title = models.CharField(max_length=200)
    customer = models.ForeignKey('tracker.Customer', on_delete=models.SET_NULL, null=True, blank=True, related_name='jobs')
    client_name = models.CharField(max_length=255, blank=True, default='')
    place = models.CharField(max_length=255, blank=True, default='', help_text='Vessel, marina or address')
    notes = models.TextField(blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=SCHEDULED, db_index=True)

    # what the client owes for the job
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    payment_due = models.DateField(null=True, blank=True)
    client_paid_on = models.DateField(null=True, blank=True)
    # what the company owes the engineer for the job
    fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    fee_paid_on = models.DateField(null=True, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['date', 'time', 'id']

    def __str__(self):
        return f'{self.date:%d/%m/%Y} {self.title}'

    @property
    def who(self):
        return self.customer.name if self.customer_id else self.client_name

    @property
    def client_owes(self):
        return bool(self.price) and not self.client_paid_on and self.status != self.CANCELLED

    @property
    def fee_owed(self):
        return bool(self.fee) and not self.fee_paid_on and self.status != self.CANCELLED

    @property
    def payment_overdue(self):
        return self.client_owes and self.payment_due is not None and self.payment_due < timezone.localdate()


class Bill(models.Model):
    """A payment the engineer has to make by a date (supplier, rent, insurance…)."""
    engineer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='bills')
    due_date = models.DateField(db_index=True)
    title = models.CharField(max_length=200)
    amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    paid_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['due_date', 'id']

    def __str__(self):
        return f'{self.due_date:%d/%m/%Y} {self.title}'

    @property
    def overdue(self):
        return not self.paid_on and self.due_date < timezone.localdate()


class VoiceNote(models.Model):
    """A dictated note for a day. Only the text is kept (no sound file), so the database stays small."""
    engineer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='voice_notes')
    date = models.DateField(db_index=True)
    transcript = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']
