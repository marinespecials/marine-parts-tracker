"""Engineer jobs: month calendar, one page per day with the voice recorder, job and bill forms.

A technician sees and edits only his own jobs, bills and voice notes; Admin/Office see everyone's
and can pick whose calendar to look at."""
import calendar
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from core.utils import to_decimal
from tracker.models import Customer
from tracker.roles import TECHNICIAN, user_role
from tracker.stock import log_activity

from .models import Bill, Job, VoiceNote

MAX_NOTE_CHARS = 20000  # a long day's worth of dictated text


# ---------- who sees what ----------

def _is_tech(user):
    return user_role(user) == TECHNICIAN


def _engineers():
    """People who can have jobs: technicians, plus anyone who already has jobs."""
    User = get_user_model()
    return User.objects.filter(Q(groups__name=TECHNICIAN) | Q(jobs__isnull=False), is_active=True).distinct().order_by('username')


def _scope(request):
    """(engineer or None, jobs, bills, notes) for the calendar being looked at."""
    if _is_tech(request.user):
        eng = request.user
    else:
        eng_id = request.GET.get('engineer') or request.POST.get('engineer_filter') or ''
        eng = get_user_model().objects.filter(pk=eng_id).first() if eng_id.isdigit() else None
    jobs, bills, notes = Job.objects.all(), Bill.objects.all(), VoiceNote.objects.all()
    if eng:
        jobs, bills, notes = jobs.filter(engineer=eng), bills.filter(engineer=eng), notes.filter(engineer=eng)
    return eng, jobs, bills, notes


def _own(request, qs, pk):
    obj = get_object_or_404(qs, pk=pk)
    if _is_tech(request.user) and obj.engineer_id != request.user.id:
        raise Http404
    return obj


def reminders(request, jobs=None, bills=None):
    """What must not be forgotten, most urgent first. Also feeds the sidebar count."""
    if jobs is None:
        _eng, jobs, bills, _notes = _scope(request)
    today = timezone.localdate()
    soon = today + timedelta(days=7)
    owed = (jobs.exclude(status=Job.CANCELLED).filter(price__gt=0, client_paid_on__isnull=True)
                .filter(Q(status=Job.DONE) | Q(payment_due__isnull=False, payment_due__lte=soon))
                .select_related('customer', 'engineer').order_by('payment_due', 'date'))
    fees = (jobs.exclude(status=Job.CANCELLED).filter(fee__gt=0, fee_paid_on__isnull=True, status=Job.DONE)
                .select_related('engineer').order_by('date'))
    due_bills = bills.filter(paid_on__isnull=True, due_date__lte=soon).select_related('engineer').order_by('due_date')
    upcoming = jobs.filter(status=Job.SCHEDULED, date__lte=today + timedelta(days=1)).select_related('customer', 'engineer')
    urgent = (sum(1 for j in owed if j.payment_overdue) + sum(1 for b in due_bills if b.due_date <= today)
              + sum(1 for j in upcoming if j.date <= today))
    return {'owed': owed, 'fees': fees, 'bills': due_bills, 'upcoming': upcoming, 'urgent': urgent,
            'owed_total': sum(j.price for j in owed), 'fees_total': sum(j.fee for j in fees),
            'bills_total': sum(b.amount or 0 for b in due_bills)}


def _keep(request, eng):
    """Query string that keeps the chosen engineer when moving between pages."""
    return f'engineer={eng.id}' if eng and not _is_tech(request.user) else ''


# ---------- calendar ----------

def month_view(request):
    eng, jobs, bills, notes = _scope(request)
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in (request.GET.get('month') or '').split('-'))
        first = date(y, m, 1)
    except (ValueError, TypeError):
        first = today.replace(day=1)
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0], weeks[-1][-1]

    by_day = {}
    for j in jobs.filter(date__range=(start, end)).select_related('customer', 'engineer'):
        by_day.setdefault(j.date, {'jobs': [], 'bills': [], 'notes': 0})['jobs'].append(j)
    for b in bills.filter(due_date__range=(start, end)):
        by_day.setdefault(b.due_date, {'jobs': [], 'bills': [], 'notes': 0})['bills'].append(b)
    for n in notes.filter(date__range=(start, end)).values_list('date', flat=True):
        by_day.setdefault(n, {'jobs': [], 'bills': [], 'notes': 0})['notes'] += 1

    empty = {'jobs': [], 'bills': [], 'notes': 0}
    weeks = [[{'date': d, 'in_month': d.month == first.month, 'today': d == today, **by_day.get(d, empty)} for d in w] for w in weeks]
    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = (first + timedelta(days=32)).replace(day=1)
    month_jobs = jobs.filter(date__year=first.year, date__month=first.month).exclude(status=Job.CANCELLED)
    return render(request, 'jobs/month.html', {
        'weeks': weeks, 'first': first, 'prev_m': prev_m, 'next_m': next_m, 'today': today,
        'engineer': eng, 'engineers': [] if _is_tech(request.user) else _engineers(), 'keep': _keep(request, eng),
        'weekdays': [_('Mon'), _('Tue'), _('Wed'), _('Thu'), _('Fri'), _('Sat'), _('Sun')],
        'r': reminders(request, jobs, bills),
        'n_done': month_jobs.filter(status=Job.DONE).count(), 'n_planned': month_jobs.filter(status=Job.SCHEDULED).count(),
    })


def day_view(request, day):
    d = parse_date(day)
    if not d:
        raise Http404
    eng, jobs, bills, notes = _scope(request)
    return render(request, 'jobs/day.html', {
        'day': d, 'prev_d': d - timedelta(days=1), 'next_d': d + timedelta(days=1), 'today': timezone.localdate(),
        'jobs': jobs.filter(date=d).select_related('customer', 'engineer'),
        'bills': bills.filter(due_date=d),
        'loose_notes': notes.filter(date=d),
        'engineer': eng, 'keep': _keep(request, eng), 'is_tech': _is_tech(request.user),
        'engineers': [] if _is_tech(request.user) else _engineers(),
    })


# ---------- jobs ----------

def _client(name):
    name = (name or '').strip()
    return Customer.objects.filter(name__iexact=name).first() if name else None


def _save_job(request, job):
    p = request.POST
    job.date = parse_date(p.get('date') or '') or job.date or timezone.localdate()
    job.time = parse_time(p.get('time') or '') if p.get('time') else None
    job.title = (p.get('title') or '').strip()[:200] or _('Job')
    name = (p.get('client') or '').strip()[:255]
    job.customer = _client(name)
    job.client_name = '' if job.customer else name
    job.place = (p.get('place') or '').strip()[:255]
    job.notes = (p.get('notes') or '').strip()
    job.status = p.get('status') if p.get('status') in dict(Job.STATUS_CHOICES) else job.status
    job.price = to_decimal(p.get('price')) if p.get('price') else None
    job.payment_due = parse_date(p.get('payment_due') or '')
    job.client_paid_on = parse_date(p.get('client_paid_on') or '')
    job.fee = to_decimal(p.get('fee')) if p.get('fee') else None
    if not _is_tech(request.user):  # only the office marks the engineer as paid
        job.fee_paid_on = parse_date(p.get('fee_paid_on') or '')
    if _is_tech(request.user):
        job.engineer = request.user
    else:
        job.engineer = get_user_model().objects.filter(pk=p.get('engineer') or 0).first() or job.engineer or request.user
    job.save()
    return job


def _job_form(request, job, is_new):
    if request.method == 'POST':
        _save_job(request, job)
        log_activity(request, 'job_created' if is_new else 'job_updated', job.title, reverse('jobs:job', args=[job.id]))
        messages.success(request, _('Job saved.'))
        return redirect(f"{reverse('jobs:day', args=[job.date.isoformat()])}")
    return render(request, 'jobs/job_form.html', {
        'job': job, 'is_new': is_new, 'is_tech': _is_tech(request.user),
        'engineers': _engineers() if not _is_tech(request.user) else [],
        'client_names': Customer.objects.filter(archived=False).order_by('name').values_list('name', flat=True),
        'today': timezone.localdate(),
    })


def job_new(request):
    d = parse_date(request.GET.get('date') or '') or timezone.localdate()
    eng = request.user
    if not _is_tech(request.user) and (request.GET.get('engineer') or '').isdigit():
        eng = get_user_model().objects.filter(pk=request.GET['engineer']).first() or eng
    job = Job(date=d, engineer=eng, created_by=request.user,
              status=Job.SCHEDULED if d > timezone.localdate() else Job.DONE)
    return _job_form(request, job, True)


def job_edit(request, job_id):
    return _job_form(request, _own(request, Job.objects.all(), job_id), False)


@require_POST
def job_action(request, job_id):
    """One-tap buttons: done, client paid, engineer paid, delete."""
    job = _own(request, Job.objects.all(), job_id)
    what, today = request.POST.get('do'), timezone.localdate()
    if what == 'done':
        job.status = Job.DONE
    elif what == 'client_paid':
        job.client_paid_on = today
    elif what == 'fee_paid' and not _is_tech(request.user):
        job.fee_paid_on = today
    elif what == 'delete':
        day = job.date
        log_activity(request, 'job_deleted', job.title)
        job.delete()
        messages.success(request, _('Job deleted.'))
        return redirect('jobs:day', day.isoformat())
    else:
        return redirect('jobs:job', job.id)
    job.save()
    log_activity(request, 'job_updated', job.title, reverse('jobs:job', args=[job.id]))
    return redirect(request.POST.get('next') or reverse('jobs:day', args=[job.date.isoformat()]))


# ---------- bills ----------

def _bill_form(request, bill, is_new):
    if request.method == 'POST':
        p = request.POST
        bill.title = (p.get('title') or '').strip()[:200] or _('Payment')
        bill.due_date = parse_date(p.get('due_date') or '') or bill.due_date or timezone.localdate()
        bill.amount = to_decimal(p.get('amount')) if p.get('amount') else None
        bill.paid_on = parse_date(p.get('paid_on') or '')
        bill.notes = (p.get('notes') or '').strip()
        if not _is_tech(request.user):
            bill.engineer = get_user_model().objects.filter(pk=p.get('engineer') or 0).first() or bill.engineer
        bill.save()
        log_activity(request, 'bill_saved', bill.title)
        messages.success(request, _('Payment reminder saved.'))
        return redirect('jobs:day', bill.due_date.isoformat())
    return render(request, 'jobs/bill_form.html', {
        'bill': bill, 'is_new': is_new, 'is_tech': _is_tech(request.user),
        'engineers': _engineers() if not _is_tech(request.user) else [],
    })


def bill_new(request):
    d = parse_date(request.GET.get('date') or '') or timezone.localdate()
    eng = request.user
    if not _is_tech(request.user) and (request.GET.get('engineer') or '').isdigit():
        eng = get_user_model().objects.filter(pk=request.GET['engineer']).first() or eng
    return _bill_form(request, Bill(due_date=d, engineer=eng), True)


def bill_edit(request, bill_id):
    return _bill_form(request, _own(request, Bill.objects.all(), bill_id), False)


@require_POST
def bill_action(request, bill_id):
    bill = _own(request, Bill.objects.all(), bill_id)
    if request.POST.get('do') == 'paid':
        bill.paid_on = timezone.localdate()
        bill.save()
    elif request.POST.get('do') == 'delete':
        day = bill.due_date
        bill.delete()
        messages.success(request, _('Payment reminder deleted.'))
        return redirect('jobs:day', day.isoformat())
    return redirect(request.POST.get('next') or reverse('jobs:day', args=[bill.due_date.isoformat()]))


# ---------- voice notes ----------

@require_POST
def voice_upload(request):
    """The recorder posts only the text (no sound file is kept), the day, and what to do with it:
    make a new job (default), add it to an existing job of that day, or keep it as a note for the day."""
    text = (request.POST.get('transcript') or '').strip()[:MAX_NOTE_CHARS]
    d = parse_date(request.POST.get('date') or '') or timezone.localdate()
    if not text:
        return JsonResponse({'error': _('Nothing was recorded.')}, status=400)

    target = request.POST.get('job') or 'new'
    if target.isdigit():
        job = _own(request, Job.objects.all(), int(target))
        job.notes = (job.notes + '\n\n' + text).strip()
        job.save(update_fields=['notes', 'updated_at'])
    elif target == 'new':
        first_line = text.split('\n')[0].strip()
        title = first_line if len(first_line) <= 80 else first_line[:77].rsplit(' ', 1)[0] + '…'
        job = Job.objects.create(
            engineer=_note_engineer(request), created_by=request.user, date=d, title=title or _('Voice note'),
            notes=text, status=Job.SCHEDULED if d > timezone.localdate() else Job.DONE)
        log_activity(request, 'job_created', job.title, reverse('jobs:job', args=[job.id]))
    else:
        VoiceNote.objects.create(engineer=_note_engineer(request), date=d, transcript=text)
        return JsonResponse({'ok': True, 'url': reverse('jobs:day', args=[d.isoformat()])})
    return JsonResponse({'ok': True, 'url': reverse('jobs:job', args=[job.id])})


def _note_engineer(request):
    """A technician's notes are his own; the office may record one for the engineer it is looking at."""
    if not _is_tech(request.user) and (request.POST.get('engineer') or '').isdigit():
        return get_user_model().objects.filter(pk=request.POST['engineer']).first() or request.user
    return request.user


@require_POST
def voice_delete(request, note_id):
    note = _own(request, VoiceNote.objects.all(), note_id)
    back = reverse('jobs:day', args=[note.date.isoformat()])
    note.delete()
    messages.success(request, _('Note deleted.'))
    return redirect(back)
