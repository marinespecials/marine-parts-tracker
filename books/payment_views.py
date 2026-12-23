"""Paid / unpaid for the book's documents: who owes us, whom we owe, and marking documents as paid."""
import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from core.utils import redirect_back
from tracker.stock import log_activity

from .models import EXPENSE, INCOME, Book, Entry

DEFAULT_TERMS = 30  # days, for clients without their own payment terms
PAID = 'PAID'


def _date(value):
    try:
        return datetime.date.fromisoformat(value or '')
    except ValueError:
        return None


def payments(request):
    today = timezone.localdate()
    books = list(Book.objects.all())
    if request.method == 'POST':  # the day payments are followed from
        start = _date(request.POST.get('payments_from'))
        if not start or start > today:
            messages.error(request, _('Enter a valid date, up to today.'))
        else:
            Book.objects.update(payments_from=start)
            log_activity(request, 'payments_start', start.strftime('%d/%m/%Y'), reverse('books:payments'))
            messages.success(request, _('Documents from %(d)s on count as unpaid until you mark them as paid.')
                             % {'d': start.strftime('%d/%m/%Y')})
        return redirect('books:payments')

    start = next((b.payments_from for b in books if b.payments_from), None)
    context = {'books': books, 'tab': 'payments', 'start': start, 'today': today,
               'suggested': start or today.replace(month=1, day=1)}
    if not start:
        return render(request, 'books/payments.html', {**context, 'hide_books': True})

    book = next((b for b in books if str(b.id) == request.GET.get('book', '')), None)
    show = request.GET.get('show') if request.GET.get('show') in (EXPENSE, PAID) else INCOME
    query = request.GET.get('q', '').strip()
    entries = Entry.objects.select_related('book', 'customer__clientfinancialprofile', 'supplier')
    if book:
        entries = entries.filter(book=book)
    totals = {kind: entries.filter(kind=kind).unpaid().owed() for kind in (INCOME, EXPENSE)}

    late = {'n': 0, 'total': 0}
    if show == PAID:
        rows = entries.filter(paid_on__isnull=False).order_by('-paid_on', '-id')
    else:
        rows = entries.filter(kind=show).unpaid().order_by('date', 'id')
    if show == INCOME:
        rows = list(rows)
        for e in rows:
            profile = getattr(e.customer, 'clientfinancialprofile', None)
            e.age = (today - e.date).days
            e.late = e.total > 0 and e.age > (profile.payment_terms_days if profile else DEFAULT_TERMS)
        late = {'n': sum(e.late for e in rows), 'total': sum(e.total for e in rows if e.late)}
        if query:
            q = query.casefold()
            rows = [e for e in rows if any(q in text.casefold() for text in (
                e.counterparty, e.document, e.mark, e.customer.name if e.customer else ''))]
    elif query:
        rows = rows.filter(Q(counterparty__icontains=query) | Q(document__icontains=query) | Q(mark__icontains=query) |
                           Q(customer__name__icontains=query) | Q(supplier__name__icontains=query))
    page = Paginator(rows, 100).get_page(request.GET.get('page'))
    if show == EXPENSE:
        for e in page.object_list:
            e.age = (today - e.date).days
    params = request.GET.copy()
    params.pop('page', None)
    keep = params.copy()
    keep.pop('book', None)
    return render(request, 'books/payments.html', {
        **context, 'book': book, 'show': show, 'query': query, 'page': page, 'late': late,
        'clients': totals[INCOME], 'suppliers': totals[EXPENSE],
        'params': params.urlencode(), 'keep': keep.urlencode(),
    })


@require_POST
def mark(request):
    """Mark the ticked documents as paid on a day, or as unpaid again."""
    ids = [int(v) for v in request.POST.getlist('ids') if v.isdigit()]
    entries = Entry.objects.filter(pk__in=ids)
    paid = request.POST.get('action') == 'paid'
    day = _date(request.POST.get('paid_on'))
    if not ids:
        messages.error(request, _('Tick the documents first.'))
    elif paid and (not day or day > timezone.localdate()):
        messages.error(request, _('Enter a valid date, up to today.'))
    else:
        # a document that already has a payment date keeps it
        ids = list(entries.filter(paid_on__isnull=paid).values_list('pk', flat=True))
        entries = Entry.objects.filter(pk__in=ids)
        names = ', '.join(filter(None, entries.values_list('document', flat=True)[:5]))
        n = entries.update(paid_on=day if paid else None)
        if n:
            log_activity(request, 'payment_marked' if paid else 'payment_unmarked', f'{n}: {names}',
                         reverse('books:payments'))
        messages.success(request, (_('%(n)s documents marked as paid.') if paid
                                   else _('%(n)s documents are unpaid again.')) % {'n': n})
    return redirect_back(request, 'books:payments')
