"""Putting myDATA documents into the books.

Every fetched document is kept as a MyDataDoc with its lines (they feed the price history). Then, for the
book:
- a document that matches an entry already in the book (same business, side, day and total, no ΜΑΡΚ yet)
  is LINKED to it: the entry gets the ΜΑΡΚ and the PDF link, nothing is added twice;
- a document dated after the last entry that came from the Excel books is CREATED as a new entry;
- an unmatched document from the time the Excel books cover stays OUTSIDE the book, listed for a check,
  because adding it automatically could count something twice;
- delivery notes and other documents without money in the books are SKIPPED;
- a cancelled document's entry (if myDATA made it) is removed again."""
import re
import time
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from tracker.models import Customer, Supplier

from . import mydata
from .linking import Matcher, _create_party
from .models import (EXPENSE, INCOME, Book, Entry, EntryLine, MyDataDoc, MyDataLine, MyDataSync)

ZERO = Decimal('0.00')
CENT = Decimal('0.01')
ROUND_SECONDS = 12            # the live server stops a request after ~30 s
REFETCH_DAYS = 45             # late documents: always look at the last weeks again
NEAR_DAYS = 5                 # an entry this many days from the document's date can still be it
DOC_DAYS = 40                 # …or this many, when the document number is the same
LATE_DAYS = 200               # …or this many, when also the total and the client / supplier are (entered late)
VAT_RATES = {'1': 24, '2': 13, '3': 6, '4': 17, '5': 9, '6': 4, '7': 0, '8': None, '9': 3, '10': 4}
CREDIT_TYPES = {'5.1', '5.2', '11.4'}
EXPENSE_TYPES_WE_ISSUE = ('13.', '14.', '15.', '16.')   # documents the buyer transmits for its own expenses


def is_skipped(invoice_type):
    """Documents that are not money for the book: delivery notes (9.x), accounting entries (17.x)…"""
    return invoice_type.startswith(('9.', '17.')) or invoice_type == '8.2'


def kind_for(direction, invoice_type):
    if direction == MyDataDoc.SALES and not invoice_type.startswith(EXPENSE_TYPES_WE_ISSUE):
        return INCOME
    return EXPENSE


def _sign(invoice_type):
    return -1 if invoice_type in CREDIT_TYPES else 1


def _key(text):
    return ' '.join(mydata.plain(text).replace('.', ' ').split())[:300]


# ---------- categories ----------

def income_category(line, invoice_type):
    cat, kind = line.get('income_category', ''), line.get('income_type', '')
    if cat == 'category1_3' or (not cat and invoice_type.startswith('2.')) or invoice_type == '11.2':
        return 'SERVICES'
    if cat in ('category1_4', 'category1_5', 'category1_7', 'category1_8', 'category1_9', 'category1_10'):
        return 'OTHER_INCOME'
    if kind in ('E3_561_003', 'E3_561_004') or invoice_type in ('11.1', '11.3', '11.5'):
        return 'SALES_RETAIL'
    if kind == 'E3_561_005' or invoice_type == '1.2':
        return 'SALES_EU'
    return 'SALES'


def expense_category(supplier, invoice_type, usual):
    """The supplier's usual category in the book, else a guess from the document type."""
    if supplier and supplier.pk in usual:
        return usual[supplier.pk]
    if invoice_type.startswith('2.'):
        return 'SERVICES_RECEIVED'
    if invoice_type == '1.2':
        return 'PURCHASES_EU'
    if invoice_type.startswith('1.'):
        return 'PURCHASES'
    return 'EXPENSES_VAT'


def usual_supplier_categories():
    counts = defaultdict(Counter)
    for sid, cat in (EntryLine.objects.filter(entry__kind=EXPENSE, entry__supplier__isnull=False)
                     .values_list('entry__supplier', 'category')):
        counts[sid][cat] += 1
    return {sid: c.most_common(1)[0][0] for sid, c in counts.items()}


# ---------- cards ----------

class Cards:
    """Finds (or makes) the client / supplier card for an ΑΦΜ and name."""

    def __init__(self):
        self.by_vat = {INCOME: {}, EXPENSE: {}}
        for model, kind in ((Customer, INCOME), (Supplier, EXPENSE)):
            for pk, vat in model.objects.exclude(tax_id='').values_list('id', 'tax_id'):
                self.by_vat[kind].setdefault(vat.strip(), pk)
        self.matchers = {}
        self.created = 0

    def get(self, kind, vat, name, recent):
        model = Customer if kind == INCOME else Supplier
        pk = self.by_vat[kind].get(vat) if vat else None
        if pk is None and name:
            if kind not in self.matchers:
                self.matchers[kind] = Matcher(kind)
            pk = self.matchers[kind].find(name)
        if pk is None:
            if not (name or vat):
                return None
            card = _create_party(model, name or f'ΑΦΜ {vat}', tax_id=vat or '')
            self.created += 1
            if kind in self.matchers:
                self.matchers[kind].add(card.name, card.pk)
        else:
            card = model.objects.get(pk=pk)
            if vat and not card.tax_id:
                card.tax_id = vat
                card.save(update_fields=['tax_id'])
        if vat:
            self.by_vat[kind][vat] = card.pk
        if recent and card.archived:  # a hidden card with a new document is in use again
            card.archived = False
            card.save(update_fields=['archived'])
        return card


# ---------- one run ----------

def excel_cutoffs():
    """Per book: the last day the Excel books cover. myDATA adds entries only after it."""
    return dict(Entry.objects.filter(source='IMPORT').values('book').annotate(d=Max('date')).values_list('book', 'd'))


def plan_tasks(start=None, today=None):
    """What to fetch: [(book id, direction, first day, last day)]. One request per business and direction
    (myDATA pages long periods itself, and allows only a few calls a minute)."""
    today = today or timezone.localdate()
    tasks = []
    for book in Book.objects.all():
        if not mydata.codes_for(book):
            continue
        for direction in (MyDataDoc.SALES, MyDataDoc.PURCHASES):
            sync = MyDataSync.objects.filter(book=book, direction=direction).first()
            first = start or (sync.fetched_until if sync and sync.fetched_until else today.replace(day=1))
            first = min(first, today - timedelta(days=REFETCH_DAYS))
            tasks.append((book.id, direction, first.isoformat(), today.isoformat()))
    return tasks


class Round:
    """What one round needs again and again, loaded once: cards by ΑΦΜ, the suppliers' usual categories,
    where the Excel books end, and the book entries still without a ΜΑΡΚ."""

    def __init__(self):
        self.cards = Cards()
        self.usual = usual_supplier_categories()
        self.cutoffs = excel_cutoffs()
        self.open_entries = {}

    def entries(self, book_id, kind):
        key = (book_id, kind)
        if key not in self.open_entries:
            self.open_entries[key] = list(Entry.objects.filter(book_id=book_id, kind=kind, mark='').only(
                'id', 'book_id', 'kind', 'date', 'document', 'net_amount', 'vat_amount', 'customer_id',
                'supplier_id', 'mark', 'drive_url'))
        return self.open_entries[key]

    def taken(self, entry):
        self.open_entries[(entry.book_id, entry.kind)].remove(entry)


def run_round(state, seconds=ROUND_SECONDS):
    """Work for a few seconds and stop (the live server ends requests after 30 s); the next round goes on.
    Fetched pages are saved in bulk first; their documents are then put in the books in timed batches.
    state is a plain dict kept in the session: {'tasks': [...], 'cont': None, 'counts': {...}, 'errors': [...]}.
    Returns True when all is done. When myDATA asks to wait, state['wait'] says how many seconds."""
    deadline = time.monotonic() + seconds
    counts = state.setdefault('counts', {})
    state['wait'] = 0
    rnd = Round()
    while True:
        if not process_pending(rnd, counts, deadline):
            break                                 # out of time, documents still waiting
        if not state['tasks'] or time.monotonic() > deadline - seconds / 2:
            break                                 # a page can take a while: fetch it in the next round
        book_id, direction, first, last = state['tasks'][0]
        book = Book.objects.get(pk=book_id)
        try:
            body = mydata.fetch_page(mydata.codes_for(book), direction, date.fromisoformat(first),
                                     date.fromisoformat(last), tuple(state['cont']) if state.get('cont') else None)
            docs, cancelled, cont = mydata.parse(body)
        except mydata.RateLimited as exc:
            state['wait'] = exc.seconds
            break
        except mydata.MyDataError as exc:
            state.setdefault('errors', []).append(f'{book.short_name}: {exc}')
            MyDataSync.objects.update_or_create(book=book, direction=direction,
                                                defaults={'last_error': str(exc)[:500], 'last_run': timezone.now()})
            state['tasks'].pop(0)
            state['cont'] = None
            continue
        state['pages'] = state.get('pages', 0) + 1
        save_page(book, docs, cancelled, counts)
        if cont:
            state['cont'] = list(cont)
        else:
            state['cont'] = None
            state['tasks'].pop(0)
            MyDataSync.objects.update_or_create(book=book, direction=direction, defaults={
                'fetched_until': date.fromisoformat(last), 'last_run': timezone.now(), 'last_error': ''})
    counts['new_cards'] = counts.get('new_cards', 0) + rnd.cards.created
    return not state['tasks'] and not MyDataDoc.objects.filter(status='').exists()


def _add(counts, result):
    if result:
        counts[result] = counts.get(result, 0) + 1


def save_page(book, docs, cancelled, counts):
    """Keep the documents of one page that are new, with their lines, in a few bulk writes. They are put in
    the books afterwards (process_pending). Which side we are on comes from the ΑΦΜ: the business also
    transmits some documents that others issued to it (e.g. expenses abroad)."""
    known = set(MyDataDoc.objects.filter(mark__in=[d['mark'] for d in docs]).values_list('mark', flat=True))
    new_docs, new_lines = [], []
    for data in docs:
        if data['mark'] in known:
            continue
        known.add(data['mark'])
        issuer_vat, counterpart_vat = data['issuer']['vat'], data['counterpart']['vat']
        if not book.tax_id or issuer_vat == book.tax_id:
            direction = MyDataDoc.SALES
        elif counterpart_vat == book.tax_id or not counterpart_vat:
            direction = MyDataDoc.PURCHASES
        else:
            _add(counts, 'wrong_business')
            continue
        other = data['counterpart'] if direction == MyDataDoc.SALES else data['issuer']
        sign = _sign(data['type'])
        kind = kind_for(direction, data['type'])
        doc = MyDataDoc(
            book=book, direction=direction, mark=data['mark'], invoice_type=data['type'], kind=kind,
            date=data['date'], series=data['series'], number=data['number'], other_vat=other['vat'][:20],
            other_name=other['name'][:255], net=sign * data['net'], vat=sign * data['vat'],
            gross=sign * data['gross'], pdf_url=data['pdf_url'], status='')
        new_docs.append(doc)
        for line in data['lines']:
            new_lines.append((doc, MyDataLine(
                line_no=line['line_no'], item_code=line['item_code'], description=line['description'],
                key=_key(line['description']), quantity=line['quantity'], net=sign * line['net'],
                vat=sign * line['vat'], vat_rate=VAT_RATES.get(line['vat_category']),
                category=income_category(line, data['type']) if kind == INCOME else '')))
    with transaction.atomic():
        MyDataDoc.objects.bulk_create(new_docs, batch_size=500)
        for doc, line in new_lines:
            line.doc = doc
        MyDataLine.objects.bulk_create([line for _doc, line in new_lines], batch_size=1000)
        for mark in cancelled:
            _add(counts, cancel(mark))


def process_pending(rnd, counts, deadline):
    """Put saved documents in the books, oldest first, until the deadline. True when none are left."""
    while True:
        batch = list(MyDataDoc.objects.filter(status='').select_related('book').order_by('date', 'id')[:50])
        if not batch:
            return True
        with transaction.atomic():
            for doc in batch:
                _add(counts, process(doc, rnd))
        if time.monotonic() > deadline:
            return not MyDataDoc.objects.filter(status='').exists()


def process(doc, rnd):
    """Put one saved document in the book: link it to its entry, add it, or leave it to check."""
    if is_skipped(doc.invoice_type):
        doc.status = MyDataDoc.SKIPPED
        doc.save(update_fields=['status'])
        return doc.status
    recent = doc.date >= timezone.localdate() - timedelta(days=365)
    card = rnd.cards.get(doc.kind, doc.other_vat, doc.other_name, recent)
    if doc.kind == EXPENSE:
        doc.lines.update(category=expense_category(card, doc.invoice_type, rnd.usual))
    cutoff = rnd.cutoffs.get(doc.book_id)
    if (entry := find_entry(doc, card, rnd.entries(doc.book_id, doc.kind))):
        link(doc, entry, card)
        rnd.taken(entry)
        doc.status = MyDataDoc.LINKED
    elif cutoff is None or doc.date > cutoff:
        doc.entry = create_entry(doc, card, list(doc.lines.all()))
        doc.status = MyDataDoc.CREATED
    else:
        doc.status = MyDataDoc.OUTSIDE
    doc.save(update_fields=['status', 'entry'])
    return doc.status


def doc_code(text):
    """'ΤΔΑ-000146' -> ('ΤΔΑ', 146); '146' -> ('', 146); text without a number -> ('', None)."""
    found = re.search(r'(\d+)\D*$', text or '')
    if not found:
        return '', None
    letters = ''.join(c for c in mydata.plain(text[:found.start()]) if c.isalpha())
    return letters, int(found.group(1))


def same_series(a, b):
    return not a or not b or a in b or b in a


def same_document(doc, entry):
    letters, number = doc_code(f'{doc.series} {doc.number}')
    e_letters, e_number = doc_code(entry.document)
    return number is not None and number == e_number and same_series(letters, e_letters)


def find_entry(doc, card, open_entries):
    """The entry already in the book for this document, without a ΜΑΡΚ yet (same book and side, a few weeks
    either way). The document number decides first; without one, the same total on the same day (or, for
    the same client / supplier, a few days apart). An entry with another document number is never taken."""
    total = abs(doc.net + doc.vat)
    field = 'customer_id' if doc.kind == INCOME else 'supplier_id'
    window = [e for e in open_entries if abs((e.date - doc.date).days) <= LATE_DAYS]
    letters, number = doc_code(f'{doc.series} {doc.number}')
    by_number = [e for e in window if same_document(doc, e)]
    if by_number:
        by_number.sort(key=lambda e: (abs(abs(e.total) - total) > CENT, card is not None and getattr(e, field) != card.pk,
                                      abs((e.date - doc.date).days)))
        best = by_number[0]
        days = abs((best.date - doc.date).days)
        if (abs(abs(best.total) - total) <= CENT and days <= DOC_DAYS or
                abs(abs(best.total) - total) <= CENT and (not card or getattr(best, field) in (None, card.pk)) or
                len(by_number) == 1 and days <= NEAR_DAYS):
            return best
    window = [e for e in window if abs((e.date - doc.date).days) <= DOC_DAYS]
    near = [e for e in window if abs((e.date - doc.date).days) <= NEAR_DAYS and abs(abs(e.total) - total) <= CENT]
    unnumbered = [e for e in near if number is None or doc_code(e.document)[1] is None]
    if card:
        mine = sorted((e for e in unnumbered if getattr(e, field) == card.pk), key=lambda e: abs((e.date - doc.date).days))
        if mine:
            return mine[0]
        # a typo in the book's number: same client / supplier, same day and total, same series
        typo = [e for e in near if e.date == doc.date and getattr(e, field) == card.pk
                and same_series(letters, doc_code(e.document)[0])]
        if len(typo) == 1:
            return typo[0]
    same_day = [e for e in unnumbered if e.date == doc.date and (not card or getattr(e, field) is None)]
    return same_day[0] if len(same_day) == 1 else None


def link(doc, entry, card):
    entry.mark = doc.mark
    fields = ['mark']
    if doc.pdf_url and not entry.drive_url:
        entry.drive_url, fields = doc.pdf_url, fields + ['drive_url']
    field = 'customer' if doc.kind == INCOME else 'supplier'
    if card and getattr(entry, f'{field}_id') is None:
        setattr(entry, field, card)
        fields.append(field)
    entry.save(update_fields=fields)
    doc.entry = entry


def create_entry(doc, card, lines):
    field = 'customer' if doc.kind == INCOME else 'supplier'
    entry = Entry.objects.create(
        book=doc.book, kind=doc.kind, date=doc.date, document=doc.document,
        counterparty=(card.name if card else doc.other_name or doc.other_vat)[:255], **{field: card},
        net_amount=doc.net, vat_amount=doc.vat, mark=doc.mark, drive_url=doc.pdf_url, source='MYDATA',
        import_key=f'mydata:{doc.mark}')
    by_group = defaultdict(lambda: ZERO)
    for line in lines:
        by_group[(line.category, line.vat_rate)] += line.net
    if not lines:   # a document without lines: one line with the whole net amount
        cat = 'SALES' if doc.kind == INCOME else expense_category(card, doc.invoice_type, {})
        by_group[(cat, None)] = doc.net
    EntryLine.objects.bulk_create([EntryLine(entry=entry, category=cat, vat_rate=rate, net=net,
                                             column='myDATA') for (cat, rate), net in by_group.items()])
    return entry


def cancel(mark):
    doc = MyDataDoc.objects.filter(mark=mark).select_related('entry').first()
    if not doc or doc.cancelled:
        return None
    doc.cancelled = True
    if doc.entry and doc.entry.source == 'MYDATA':
        doc.entry.delete()
        doc.entry = None
    doc.status = MyDataDoc.CANCELLED
    doc.save(update_fields=['cancelled', 'entry', 'status'])
    return 'cancelled'


def add_outside(doc, user=None, cards=None):
    """Put a document that stayed OUTSIDE into the book after all (the user checked it is missing)."""
    if doc.status != MyDataDoc.OUTSIDE or doc.entry_id:
        return None
    card = (cards or Cards()).get(doc.kind, doc.other_vat, doc.other_name, recent=False)
    entry = create_entry(doc, card, list(doc.lines.all()))
    entry.created_by = user
    entry.save(update_fields=['created_by'])
    doc.entry, doc.status = entry, MyDataDoc.CREATED
    doc.save(update_fields=['entry', 'status'])
    return entry


def outside_groups():
    """Documents left OUTSIDE, one group per business, side and ΑΦΜ, biggest total first."""
    groups = {}
    names = {}
    for model in (Customer, Supplier):
        for vat, name in model.objects.exclude(tax_id='').values_list('tax_id', 'name'):
            names.setdefault(vat, name)
    for doc in MyDataDoc.objects.filter(status=MyDataDoc.OUTSIDE).select_related('book').order_by('-date'):
        key = (doc.book_id, doc.kind, doc.other_vat or doc.other_name)
        g = groups.setdefault(key, {'book': doc.book, 'kind': doc.kind, 'vat': doc.other_vat,
                                    'name': doc.other_name or names.get(doc.other_vat, ''), 'docs': [],
                                    'total': ZERO, 'key': f'{doc.book_id}-{doc.kind}-{doc.other_vat or doc.pk}'})
        g['docs'].append(doc)
        g['total'] += doc.gross
    return sorted(groups.values(), key=lambda g: -abs(g['total']))


def summary():
    """Counts per business and status for the myDATA page."""
    rows = {}
    for book_id, status, n in MyDataDoc.objects.values_list('book', 'status').annotate(n=Count('id')):
        rows.setdefault(book_id, {})[status] = n
    return rows

