"""Έσοδα-Έξοδα pages: yearly overview, entries list, add/edit, Excel import and export."""
import datetime
import io
import os
import shutil
import tempfile
from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Min, Max, Q, Sum
from django.db.models.functions import ExtractMonth, ExtractYear
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from core.utils import to_decimal
from tracker.models import Customer, Supplier
from tracker.stock import log_activity

from .importer import apply_files, plan_files
from .linking import link_entries
from .models import (CATEGORY_CHOICES, CATEGORY_KIND, EXPENSE, EXPENSE_CATEGORIES, INCOME, INCOME_CATEGORIES,
                     VAT_RATES, Book, Entry, EntryLine)

ZERO = Decimal('0.00')
CATEGORY_LABELS = dict(CATEGORY_CHOICES)


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _scope(request):
    """Book filter shared by all pages: ?book=<id>, empty = both books."""
    books = list(Book.objects.all())
    book = next((b for b in books if str(b.id) == request.GET.get('book', '')), None)
    entries = Entry.objects.all()
    lines = EntryLine.objects.all()
    if book:
        entries = entries.filter(book=book)
        lines = lines.filter(entry__book=book)
    return books, book, entries, lines


def overview(request):
    books, book, entries, lines = _scope(request)
    years = list(entries.annotate(y=ExtractYear('date')).values_list('y', flat=True).distinct().order_by('-y'))
    year = _int(request.GET.get('year'), years[0] if years else timezone.localdate().year)

    # Every year: income and expenses (net), for the trend chart and table
    per_year = defaultdict(lambda: {'income': ZERO, 'expenses': ZERO})
    for row in lines.annotate(y=ExtractYear('entry__date')).values('y', 'entry__kind').annotate(t=Sum('net')):
        per_year[row['y']]['income' if row['entry__kind'] == INCOME else 'expenses'] += row['t'] or ZERO
    trend = [{'year': y, **v, 'result': v['income'] - v['expenses']} for y, v in sorted(per_year.items())]

    # The chosen year, month by month
    y_lines = lines.filter(entry__date__year=year)
    y_entries = entries.filter(date__year=year)
    months = {m: {'month': m, 'name': _month_name(m), 'income': ZERO, 'expenses': ZERO,
                  'vat_out': ZERO, 'vat_in': ZERO} for m in range(1, 13)}
    for row in y_lines.annotate(m=ExtractMonth('entry__date')).values('m', 'entry__kind').annotate(t=Sum('net')):
        months[row['m']]['income' if row['entry__kind'] == INCOME else 'expenses'] += row['t'] or ZERO
    for row in y_entries.annotate(m=ExtractMonth('date')).values('m', 'kind').annotate(t=Sum('vat_amount')):
        months[row['m']]['vat_out' if row['kind'] == INCOME else 'vat_in'] += row['t'] or ZERO
    month_rows = []
    for m in months.values():
        m['result'] = m['income'] - m['expenses']
        month_rows.append(m)
    totals = {k: sum((m[k] for m in month_rows), ZERO) for k in ('income', 'expenses', 'vat_out', 'vat_in', 'result')}
    quarters = []
    for q in range(4):
        part = month_rows[q * 3:q * 3 + 3]
        out, vin = sum((m['vat_out'] for m in part), ZERO), sum((m['vat_in'] for m in part), ZERO)
        quarters.append({'name': f'{q + 1}ο τρίμηνο', 'vat_out': out, 'vat_in': vin, 'balance': out - vin})

    # The chosen year, by category
    by_cat = {row['category']: row['t'] or ZERO for row in y_lines.values('category').annotate(t=Sum('net'))}
    income_cats = [{'code': c, 'label': l, 'total': by_cat.get(c, ZERO)} for c, l in INCOME_CATEGORIES if by_cat.get(c)]
    expense_cats = [{'code': c, 'label': l, 'total': by_cat.get(c, ZERO)} for c, l in EXPENSE_CATEGORIES if by_cat.get(c)]

    # Biggest clients and suppliers of the year
    top_clients = list(y_entries.filter(kind=INCOME, customer__isnull=False).values('customer_id', 'customer__name')
                       .annotate(t=Sum('net_amount'), n=Count('id')).order_by('-t')[:8])
    top_suppliers = list(y_entries.filter(kind=EXPENSE, supplier__isnull=False).values('supplier_id', 'supplier__name')
                         .annotate(t=Sum('net_amount'), n=Count('id')).order_by('-t')[:8])

    previous = per_year.get(year - 1)
    return render(request, 'books/overview.html', {
        'books': books, 'book': book, 'years': years, 'year': year,
        'months': month_rows, 'totals': totals, 'quarters': quarters,
        'income_cats': income_cats, 'expense_cats': expense_cats,
        'top_clients': top_clients, 'top_suppliers': top_suppliers,
        'trend': trend, 'previous': previous,
        'has_year_totals': y_entries.filter(document='ΣΥΝΟΛΟ ΕΤΟΥΣ').exists(),
        'chart': {'years': [t['year'] for t in trend], 'income': [float(t['income']) for t in trend],
                  'expenses': [float(t['expenses']) for t in trend]},
        'n_entries': entries.count(), 'keep': f'year={year}',
    })


def _month_name(m):
    return ['Ιανουάριος', 'Φεβρουάριος', 'Μάρτιος', 'Απρίλιος', 'Μάιος', 'Ιούνιος', 'Ιούλιος',
            'Αύγουστος', 'Σεπτέμβριος', 'Οκτώβριος', 'Νοέμβριος', 'Δεκέμβριος'][m - 1]


def _filtered_entries(request):
    books, book, entries, _lines = _scope(request)
    f = {
        'year': _int(request.GET.get('year')), 'month': _int(request.GET.get('month')),
        'kind': request.GET.get('kind', '') if request.GET.get('kind') in (INCOME, EXPENSE) else '',
        'category': request.GET.get('category', '') if request.GET.get('category') in CATEGORY_LABELS else '',
        'q': request.GET.get('q', '').strip(),
    }
    if f['year']:
        entries = entries.filter(date__year=f['year'])
    if f['month']:
        entries = entries.filter(date__month=f['month'])
    if f['kind']:
        entries = entries.filter(kind=f['kind'])
    if f['category']:
        entries = entries.filter(lines__category=f['category']).distinct()
    if f['q']:
        entries = entries.filter(Q(counterparty__icontains=f['q']) | Q(document__icontains=f['q']) |
                                 Q(mark__icontains=f['q']) | Q(notes__icontains=f['q']))
    return books, book, entries, f


def entry_list(request):
    books, book, entries, f = _filtered_entries(request)
    entries = entries.select_related('book').prefetch_related('lines')
    sums = entries.aggregate(
        income=Sum('net_amount', filter=Q(kind=INCOME)), expenses=Sum('net_amount', filter=Q(kind=EXPENSE)),
        vat_out=Sum('vat_amount', filter=Q(kind=INCOME)), vat_in=Sum('vat_amount', filter=Q(kind=EXPENSE)))
    page = Paginator(entries.order_by('-date', '-id'), 100).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    keep = query.copy()
    keep.pop('book', None)
    years = Entry.objects.dates('date', 'year', order='DESC')
    return render(request, 'books/entries.html', {
        'books': books, 'book': book, 'page': page, 'f': f, 'sums': {k: v or ZERO for k, v in sums.items()},
        'query': query.urlencode(), 'keep': keep.urlencode(), 'years': [d.year for d in years],
        'month_choices': [(m, _month_name(m)) for m in range(1, 13)],
        'income_categories': INCOME_CATEGORIES, 'expense_categories': EXPENSE_CATEGORIES,
    })


def export_entries(request):
    """The filtered entries as an Excel file (for the accountant or for checking)."""
    import openpyxl
    from openpyxl.styles import Font
    _books, _book, entries, f = _filtered_entries(request)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Έσοδα-Έξοδα'
    head = ['Βιβλίο', 'Ημερομηνία', 'Είδος', 'Παραστατικό', 'Πελάτης / Προμηθευτής', 'Κατηγορία',
            'ΦΠΑ %', 'Καθαρό', 'ΦΠΑ', 'Σύνολο', 'ΜΑΡΚ', 'Πληρώθηκε', 'Σημειώσεις']
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
    for e in entries.select_related('book').prefetch_related('lines').order_by('date', 'id'):
        cats = ', '.join(sorted({str(CATEGORY_LABELS.get(line.category, line.category)) for line in e.lines.all()}))
        rates = ', '.join(sorted({f'{line.vat_rate}%' for line in e.lines.all() if line.vat_rate is not None}))
        ws.append([e.book.short_name, e.date, 'Έσοδο' if e.kind == INCOME else 'Έξοδο', e.document,
                   e.counterparty, cats, rates, float(e.net_amount), float(e.vat_amount), float(e.total),
                   e.mark, e.paid_on, e.notes])
    for col, width in zip('ABCDEFGHIJKLM', (12, 12, 8, 16, 45, 28, 9, 12, 10, 12, 18, 12, 30)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2):
        row[1].number_format = row[11].number_format = 'DD/MM/YYYY'
        for c in row[7:10]:
            c.number_format = '#,##0.00'
    out = io.BytesIO()
    wb.save(out)
    name = f"esoda-exoda-{f['year'] or 'ola'}.xlsx"
    response = HttpResponse(out.getvalue(),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    return response


# ------------------------------------------------------------------ add / edit / delete
def _form_context(request, entry):
    line = entry.lines.first() if entry.pk else None
    return {
        'entry': entry, 'line': line, 'books': Book.objects.all(), 'vat_rates': VAT_RATES,
        'multi_line': entry.pk and entry.lines.count() > 1,
        'income_categories': INCOME_CATEGORIES, 'expense_categories': EXPENSE_CATEGORIES,
        'names': list(Customer.objects.values_list('name', flat=True)) +
                 list(Supplier.objects.values_list('name', flat=True)),
    }


def _save_entry(request, entry):
    """Fill an entry from the form. Returns an error message or None."""
    post = request.POST
    book = Book.objects.filter(pk=_int(post.get('book'))).first()
    if not book:
        return _('Choose a book.')
    try:
        date = datetime.date.fromisoformat(post.get('date', ''))
    except ValueError:
        return _('Enter a valid date.')
    multi = entry.pk and entry.lines.count() > 1
    category = post.get('category', '')
    if not multi and category not in CATEGORY_KIND:
        return _('Choose a category.')
    kind = entry.kind if multi else CATEGORY_KIND[category]
    try:
        paid_on = datetime.date.fromisoformat(post['paid_on']) if post.get('paid_on') else None
    except ValueError:
        return _('Enter a valid payment date.')
    before = (entry.kind, entry.counterparty) if entry.pk else None
    entry.book, entry.date, entry.kind, entry.paid_on = book, date, kind, paid_on
    entry.document = post.get('document', '').strip()[:60]
    entry.counterparty = post.get('counterparty', '').strip()[:255]
    entry.mark = ''.join(ch for ch in post.get('mark', '') if ch.isdigit())[:20]
    entry.drive_url = post.get('drive_url', '').strip()[:500] if post.get('drive_url', '').startswith('http') else ''
    entry.notes = post.get('notes', '').strip()
    entry.vat_amount = to_decimal(post.get('vat_amount'))
    if (entry.kind, entry.counterparty) != before:      # new name or type: find its card again
        entry.customer = entry.supplier = None
    if not entry.pk:
        entry.created_by = request.user
    entry.save()
    if not multi:
        rate = _int(post.get('vat_rate'))
        net = to_decimal(post.get('net'))
        entry.lines.all().delete()
        EntryLine.objects.create(entry=entry, category=category, net=net,
                                 vat_rate=rate if rate in VAT_RATES else None)
    entry.recalc_net()
    entry.save(update_fields=['net_amount'])
    if not (entry.customer_id or entry.supplier_id):
        link_entries(Entry.objects.filter(pk=entry.pk))
    return None


def entry_new(request):
    entry = Entry(date=timezone.localdate(), book=Book.objects.first())
    if request.GET.get('kind') == INCOME:
        entry.kind = INCOME
    if request.method == 'POST':
        error = _save_entry(request, entry)
        if not error:
            log_activity(request, 'book_entry_created', entry, reverse('books:entry_edit', args=[entry.id]))
            messages.success(request, _('Entry saved.'))
            if 'another' in request.POST:
                return redirect(f"{reverse('books:entry_new')}?kind={entry.kind}")
            return redirect(f"{reverse('books:entries')}?year={entry.date.year}")
        messages.error(request, error)
    return render(request, 'books/entry_form.html', _form_context(request, entry))


def entry_edit(request, entry_id):
    entry = get_object_or_404(Entry, pk=entry_id)
    if request.method == 'POST':
        error = _save_entry(request, entry)
        if not error:
            log_activity(request, 'book_entry_updated', entry, reverse('books:entry_edit', args=[entry.id]))
            messages.success(request, _('Entry saved.'))
            return redirect(f"{reverse('books:entries')}?year={entry.date.year}")
        messages.error(request, error)
    return render(request, 'books/entry_form.html', _form_context(request, entry))


@require_POST
def entry_delete(request, entry_id):
    entry = get_object_or_404(Entry, pk=entry_id)
    year = entry.date.year
    log_activity(request, 'book_entry_deleted', entry)
    entry.delete()
    messages.success(request, _('Entry deleted.'))
    return redirect(f"{reverse('books:entries')}?year={year}")


# ------------------------------------------------------------------ import
SESSION_KEY = 'books_import_dir'


def _clear_upload(request):
    folder = request.session.pop(SESSION_KEY, None)
    if folder and os.path.isdir(folder) and folder.startswith(tempfile.gettempdir()):
        shutil.rmtree(folder, ignore_errors=True)


def _plans(folder):
    return plan_files([(os.path.join(folder, name), name.split('__', 1)[-1]) for name in sorted(os.listdir(folder))])


def import_books(request):
    """Upload one or more 'Βιβλίο εσόδων/εξόδων' Excel files, check them, then import."""
    if request.method == 'POST' and request.POST.get('step') == 'upload':
        files = request.FILES.getlist('files')
        if not files:
            messages.error(request, _('Choose at least one Excel file.'))
            return redirect('books:import')
        _clear_upload(request)
        folder = tempfile.mkdtemp(prefix='books-')
        for n, f in enumerate(files):
            if not f.name.lower().endswith('.xlsx') or f.size > 10 * 1024 * 1024:
                continue
            safe = ''.join(ch for ch in os.path.basename(f.name) if ch not in '<>:"/\\|?*')[:120]
            with open(os.path.join(folder, f'{n:03d}__{safe}'), 'wb') as out:
                for chunk in f.chunks():
                    out.write(chunk)
        request.session[SESSION_KEY] = folder
        return redirect('books:import')

    folder = request.session.get(SESSION_KEY)
    if folder and not os.path.isdir(folder):
        request.session.pop(SESSION_KEY, None)
        folder = None

    if request.method == 'POST' and request.POST.get('step') == 'confirm' and folder:
        result = apply_files(_plans(folder), request.user)
        _clear_upload(request)
        log_activity(request, 'book_import', f"{result['entries']} entries, {result['cards_new']} cards",
                     reverse('books:overview'))
        messages.success(request, _('Imported %(n)s new entries. %(c)s new client/supplier cards, %(u)s filled in.') % {
            'n': result['entries'], 'c': result['cards_new'], 'u': result['cards_updated']})
        return redirect('books:parties' if not result['entries'] else 'books:overview')

    if request.method == 'POST' and request.POST.get('step') == 'rename':
        b = Book.objects.filter(pk=_int(request.POST.get('book'))).first()
        name = request.POST.get('short_name', '').strip()[:60]
        if b and name:
            b.short_name = name
            b.save(update_fields=['short_name'])
            messages.success(request, _('Saved.'))
        return redirect('books:import')

    if request.method == 'POST' and request.POST.get('step') == 'cancel':
        _clear_upload(request)
        return redirect('books:import')

    planned = _plans(folder) if folder else {'books': [], 'lists': [], 'errors': []}
    plans = planned['books']
    return render(request, 'books/import.html', {
        'plans': plans, 'errors': planned['errors'], 'lists': planned['lists'],
        'n_new': sum(p['n_new'] for p in plans if not p['failed_checks']),
        'n_cards': sum(len(p['new']) + len(p['update']) for p in planned['lists']),
        'books': Book.objects.annotate(n=Count('entries'), first=Min('entries__date'), last=Max('entries__date')),
    })
