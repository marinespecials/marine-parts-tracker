"""Client and supplier cards (καρτέλες): everything the books and the tracker know about one company,
on one printable page."""
import datetime
import io
from urllib.parse import quote, urlencode
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, F, Max, Min, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from tracker import parties as party_rules
from tracker.models import Customer, PurchaseOrder, Supplier
from tracker.stock import log_activity

from .linking import link_entries, merge, similar_parties
from .price_views import last_prices_for
from .models import CATEGORY_CHOICES, EXPENSE, INCOME, Book, Entry, EntryLine

ZERO = Decimal('0.00')
CATEGORY_LABELS = dict(CATEGORY_CHOICES)
PARTY = {
    'clients': {'model': Customer, 'kind': INCOME, 'field': 'customer'},
    'suppliers': {'model': Supplier, 'kind': EXPENSE, 'field': 'supplier'},
}


def _which(which):
    if which not in PARTY:
        raise Http404
    return PARTY[which]


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _remove_message(request, deleted, hidden):
    if deleted:
        messages.success(request, _('%(n)s cards deleted.') % {'n': deleted})
    if hidden:
        messages.success(request, _('%(n)s cards had history (book entries, invoices or orders), so they were hidden '
                                    'instead: the books keep them, and “Show hidden” brings them back.') % {'n': hidden})


def _query(**params):
    """Query string of the filters in use. `keep` never has the book: the book switch adds its own."""
    return urlencode({k: v for k, v in params.items() if v})


def party_list(request, which):
    p = _which(which)
    model = p['model']
    if request.method == 'POST':
        ids = [i for i in (_int(v) for v in request.POST.getlist('ids')) if i]
        if request.POST.get('action') == 'restore':
            for party in model.objects.filter(pk__in=ids):
                party_rules.restore(party)
            messages.success(request, _('%(n)s cards are shown again.') % {'n': len(ids)})
        elif ids:
            names = ', '.join(model.objects.filter(pk__in=ids).order_by('name').values_list('name', flat=True)[:5])
            deleted, hidden = party_rules.remove_many(model, ids)
            log_activity(request, 'party_removed', f'{len(ids)}: {names}', reverse('books:parties', args=[which]))
            _remove_message(request, deleted, hidden)
        else:
            messages.error(request, _('Tick the cards first.'))
        return redirect(request.get_full_path())
    books = list(Book.objects.all())
    book = next((b for b in books if str(b.id) == request.GET.get('book', '')), None)
    year = _int(request.GET.get('year'))
    before = _int(request.GET.get('before'))
    query = request.GET.get('q', '').strip()
    show_hidden = bool(request.GET.get('hidden'))

    cond = Q()
    if book:
        cond &= Q(book_entries__book=book)
    if year:
        cond &= Q(book_entries__date__year=year)
    parties = model.objects.annotate(
        n=Count('book_entries', filter=cond), net=Sum('book_entries__net_amount', filter=cond),
        vat=Sum('book_entries__vat_amount', filter=cond), last=Max('book_entries__date', filter=cond),
        **_tracker_columns(which), owed=_owed(p['field'], book, year))
    if query:
        ids = model.objects.filter(Q(name__icontains=query) | Q(tax_id__icontains=query) |
                                   Q(book_aliases__name__icontains=query)).values('id')
        parties = parties.filter(id__in=ids)
    # without filters: everyone with book entries, orders or invoices; a search looks through every card
    n_idle = 0
    if not request.GET.get('all') and not show_hidden and not query:
        active = Q(n__gt=0)
        if not book and not year:
            active |= Q(n_docs__gt=0)
        n_idle = parties.filter(archived=False).exclude(active).count() if not (book or year or before) else 0
        parties = parties.filter(active)
    parties = parties.filter(archived=show_hidden)
    if before:  # nothing in the books since that year
        since = datetime.date(before, 1, 1)
        parties = parties.filter(Q(last__lt=since) | Q(last__isnull=True), Q(last_doc__lt=since) | Q(last_doc__isnull=True))
    parties = parties.order_by('last' if before else F('net').desc(nulls_last=True), 'name')
    shown = Entry.objects.filter(**{f"{p['field']}__in": parties.values('id')})
    if book:
        shown = shown.filter(book=book)
    if year:
        shown = shown.filter(date__year=year)
    totals = shown.aggregate(net=Sum('net_amount'), vat=Sum('vat_amount'), n=Count('id'))
    years = _years(p['kind'])
    page = Paginator(parties, 100).get_page(request.GET.get('page'))
    for party in page.object_list:
        dates = [party.last] if book or year else [party.last, party.last_doc]
        party.last_seen = max((d for d in dates if d), default=None)
    filters = {'year': year, 'q': query, 'before': before, 'hidden': '1' if show_hidden else ''}
    return render(request, 'books/party_list.html', {
        'which': which, 'kind': p['kind'], 'page': page, 'totals': totals, 'books': books, 'book': book,
        'year': year, 'years': years, 'query': query,
        'keep': _query(**filters, all='1' if request.GET.get('all') else ''),
        'keep_book': _query(book=book.id if book else '', **filters), 'show_all': bool(request.GET.get('all')),
        'n_idle': n_idle, 'before': before, 'show_hidden': show_hidden,
        'n_hidden': model.objects.filter(archived=True).count(),
        'unlinked': Entry.objects.filter(kind=p['kind'], **{f"{p['field']}__isnull": True}).count(),
        'tab': which,
    })


def _owed(field, book, year):
    """What is unpaid in the books, per card."""
    rows = Entry.objects.unpaid().filter(**{field: OuterRef('pk')})
    if book:
        rows = rows.filter(book=book)
    if year:
        rows = rows.filter(date__year=year)
    return Subquery(rows.order_by().values(field).annotate(t=Sum(F('net_amount') + F('vat_amount'))).values('t'))


def _tracker_columns(which):
    """Number of orders and invoices, amount and last date per card. Subqueries, because joining them would multiply the book sums."""
    from finance.models import Invoice
    if which == 'clients':
        docs, link = Invoice.objects.exclude(status__in=['DRAFT', 'VOID']), 'customer'
        amount = docs.filter(status__in=['UNPAID', 'OVERDUE'])
    else:
        docs, link = PurchaseOrder.objects.all(), 'supplier'
        amount = docs

    def per_card(rows, total):
        return Subquery(rows.filter(**{link: OuterRef('pk')}).order_by().values(link).annotate(t=total).values('t'))
    return {'n_docs': Coalesce(per_card(docs, Count('id')), 0), 'amount': per_card(amount, Sum('total_amount')),
            'last_doc': per_card(docs, Max('issue_date'))}


def _years(kind):
    return sorted({d.year for d in Entry.objects.filter(kind=kind).dates('date', 'year')}, reverse=True)


def party_card(request, which, party_id):
    p = _which(which)
    party = get_object_or_404(p['model'], pk=int(party_id))

    if request.method == 'POST' and request.POST.get('action') in ('remove', 'restore'):
        if request.POST['action'] == 'restore':
            party_rules.restore(party)
            messages.success(request, _('%(name)s is shown again.') % {'name': party.name})
            return redirect('books:party', which=which, party_id=party.pk)
        name = party.name
        result = party_rules.remove(party)
        log_activity(request, 'party_removed', name, reverse('books:parties', args=[which]))
        if result == 'deleted':
            messages.success(request, _('%(name)s deleted.') % {'name': name})
            return redirect('books:parties', which=which)
        messages.success(request, _('%(name)s has history, so it was hidden instead of deleted. The books keep it.')
                         % {'name': name})
        return redirect('books:party', which=which, party_id=party.pk)

    if request.method == 'POST' and request.POST.get('merge_from'):
        other = p['model'].objects.filter(pk=_int(request.POST.get('merge_from'))).first()
        if other and other.pk != party.pk:
            name = other.name
            merge(other, party)
            log_activity(request, 'party_merged', f'{name} → {party.name}',
                         reverse('books:party', args=[which, party.pk]))
            messages.success(request, _('%(a)s was joined into %(b)s.') % {'a': name, 'b': party.name})
        return redirect('books:party', which=which, party_id=party.pk)

    books = list(Book.objects.all())
    book = next((b for b in books if str(b.id) == request.GET.get('book', '')), None)
    all_entries = Entry.objects.filter(**{p['field']: party})
    years = sorted({d.year for d in all_entries.dates('date', 'year')}, reverse=True)
    year = _int(request.GET.get('year'))
    entries = all_entries
    if book:
        entries = entries.filter(book=book)
    if year:
        entries = entries.filter(date__year=year)
    entries = list(entries.select_related('book').prefetch_related('lines').order_by('date', 'id'))

    running = ZERO
    for e in entries:
        running += e.total
        e.running = running
    sums = {'net': sum((e.net_amount for e in entries), ZERO), 'vat': sum((e.vat_amount for e in entries), ZERO)}
    sums['total'] = sums['net'] + sums['vat']

    # Every year (not only the shown one), per book
    per_year = []
    scoped = all_entries.filter(book=book) if book else all_entries
    for row in scoped.values('date__year').annotate(n=Count('id'), net=Sum('net_amount'), vat=Sum('vat_amount'),
                                                    ).order_by('-date__year'):
        by_book = {r['book']: r['t'] for r in scoped.filter(date__year=row['date__year'])
                   .values('book').annotate(t=Sum('net_amount'))}
        per_year.append({'year': row['date__year'], 'n': row['n'], 'net': row['net'], 'vat': row['vat'],
                         'total': (row['net'] or ZERO) + (row['vat'] or ZERO),
                         'books': [by_book.get(b.id, ZERO) for b in books]})
    by_category = [{'label': CATEGORY_LABELS.get(r['category'], r['category']), 'vat_rate': r['vat_rate'],
                    'net': r['t']}
                   for r in EntryLine.objects.filter(entry__in=[e.pk for e in entries])
                   .values('category', 'vat_rate').annotate(t=Sum('net')).order_by('-t')]

    if request.GET.get('export') == 'xlsx':
        return _export(party, entries, which, year)

    tracker = _tracker_links(party, which)
    unpaid = scoped.unpaid()
    owed = {**unpaid.owed(), 'oldest': unpaid.aggregate(d=Min('date'))['d']}
    return render(request, 'books/party_card.html', {
        **_activity(party, which),
        'which': which, 'kind': p['kind'], 'party': party, 'entries': entries, 'sums': sums,
        'per_year': per_year, 'by_category': by_category, 'books': books, 'book': book,
        'year': year, 'years': years, 'tracker': tracker,
        'owed': owed, 'follows_payments': any(b.payments_from for b in books), 'today': timezone.localdate(),
        'span': all_entries.aggregate(first=Min('date'), last=Max('date'), n=Count('id')),
        'aliases': party.book_aliases.order_by('name'),
        'similar': similar_parties(party),
        'others': p['model'].objects.exclude(pk=party.pk).filter(archived=False).order_by('name').only('id', 'name'),
        'usage': party_rules.usage(party),
        'item_prices': last_prices_for(party, which),
        'printed': timezone.localtime(), 'tab': which,
        'keep': _query(year=year), 'keep_book': _query(book=book.id if book else '', year=year),
    })


def _activity(party, which):
    """Orders, invoices, prices and settings from the rest of the app, shown under the book figures."""
    if which == 'clients':
        from finance.views import client_activity
        return client_activity(party)
    from tracker.views import supplier_activity
    return supplier_activity(party)


def _tracker_links(party, which):
    """The app's own totals for this company, for the top of the card."""
    from finance.models import Invoice
    if which == 'clients':
        docs = Invoice.objects.filter(customer=party)
        invoices = docs.filter(status__in=['UNPAID', 'OVERDUE', 'PAID'])
        return {
            'n_invoices': invoices.count(),
            'n_orders': docs.filter(status__in=['PENDING', 'PROCESSING', 'DELIVERED']).count(),
            'open': invoices.filter(status__in=['UNPAID', 'OVERDUE']).aggregate(t=Sum('total_amount'))['t'] or ZERO,
        }
    pos = party.purchaseorder_set.all()
    return {'n_pos': pos.count(), 'po_total': pos.aggregate(t=Sum('total_amount'))['t'] or ZERO,
            'n_prices': party.prices.count()}


def _export(party, entries, which, year):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = (_('Client') if which == 'clients' else _('Supplier'))[:30]
    ws.append([party.name])
    ws['A1'].font = Font(bold=True, size=13)
    ws.append([f"{_('ΑΦΜ')} {party.tax_id}" if party.tax_id else ''])
    ws.append([])
    ws.append([_('Date'), _('Book'), _('Document'), _('Book line'), _('Category'), _('Net amount'), _('VAT'),
               _('Total'), _('Running total'), _('Paid on'), _('ΜΑΡΚ')])
    for cell in ws[4]:
        cell.font = Font(bold=True)
    for e in entries:
        ws.append([e.date, e.book.short_name, e.document, e.counterparty,
                   ', '.join(str(CATEGORY_LABELS.get(line.category, line.category)) for line in e.lines.all()),
                   float(e.net_amount), float(e.vat_amount), float(e.total), float(e.running), e.paid_on, e.mark])
        ws.cell(ws.max_row, 1).number_format = 'DD/MM/YYYY'
        ws.cell(ws.max_row, 10).number_format = 'DD/MM/YYYY'
    for col, width in zip('ABCDEFGHIJK', (11, 10, 14, 40, 28, 12, 11, 12, 13, 11, 18)):
        ws.column_dimensions[col].width = width
    out = io.BytesIO()
    wb.save(out)
    response = HttpResponse(out.getvalue(),
                            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    name = ' '.join(''.join(c for c in party.name if c.isalnum() or c in ' -_').split())[:50] or 'card'
    name += f'-{year}.xlsx' if year else '.xlsx'
    response['Content-Disposition'] = f"attachment; filename=\"card.xlsx\"; filename*=UTF-8''{quote(name)}"
    return response


def relink_view(request, which):
    """Put book lines that have no client/supplier yet on a card."""
    _which(which)
    if request.method == 'POST':
        linked, created = link_entries()
        messages.success(request, _('%(n)s book lines put on a card, %(c)s new cards.') % {'n': linked, 'c': created})
    return redirect('books:parties', which=which)
