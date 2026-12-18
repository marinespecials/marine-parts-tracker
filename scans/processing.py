"""From an uploaded stack to filed documents: checking pages in rounds, cutting documents,
guessing details from QR codes and the books, naming and filing in Drive."""
import re
import time
from decimal import Decimal

from django.utils import timezone

from books.linking import Matcher
from books.models import EXPENSE, INCOME, Book, Entry
from tracker.models import Customer, Supplier

from . import drive, pdf
from .models import FOLDER_FOR_TYPE, SALES, SUPPLIER, ScanBatch, ScanDoc

ROUND_SECONDS = 8            # the live server stops a request after ~30 s
MAX_BYTES = 60 * 1024 * 1024
MAX_PAGES = 300
MONTHS = ['Ιανουάριος', 'Φεβρουάριος', 'Μάρτιος', 'Απρίλιος', 'Μάιος', 'Ιούνιος', 'Ιούλιος',
          'Αύγουστος', 'Σεπτέμβριος', 'Οκτώβριος', 'Νοέμβριος', 'Δεκέμβριος']


def new_batch(upload, user, each_page_separate=False):
    """Check the upload is a readable PDF and keep it; raises ValueError with a message for the user."""
    if upload.size > MAX_BYTES:
        raise ValueError('too_big')
    data = upload.read()
    if not data.startswith(b'%PDF'):
        raise ValueError('not_pdf')
    try:
        doc = pdf.open_pdf(data)
    except ValueError:
        raise ValueError('not_pdf')
    try:
        count = len(doc)
    finally:
        doc.close()
    if not count:
        raise ValueError('not_pdf')
    if count > MAX_PAGES:
        raise ValueError('too_many')
    return ScanBatch.objects.create(uploaded_by=user, filename=(upload.name or '')[:255], pdf=data,
                                    page_count=count, each_page_separate=each_page_separate)


def process_round(batch, seconds=ROUND_SECONDS):
    """Do some of the work and save; call again until batch.done."""
    started = time.monotonic()
    doc = pdf.open_pdf(bytes(batch.pdf))
    try:
        pages = list(batch.pages)
        while len(pages) < batch.page_count:                          # 1. which sheets are blank
            pages.append({'blank': pdf.is_blank(pdf.page_image(doc, len(pages), pdf.BLANK_DPI))})
            if time.monotonic() - started > seconds:
                break
        batch.pages = pages
        if len(pages) == batch.page_count and not batch.groups and not batch.docs.exists():
            batch.groups = pdf.group_pages(pages, batch.each_page_separate)
            if not batch.groups:
                batch.done = True
        groups = list(batch.groups)
        position = batch.docs.count()
        while groups and len(pages) == batch.page_count and time.monotonic() - started <= seconds:
            group = groups.pop(0)                                    # 2. cut one document out
            _make_doc(batch, doc, group, position)
            position += 1
            batch.groups = groups
            if not groups:
                batch.done = True
    finally:
        doc.close()
    if batch.done:
        batch.pdf = b''   # the documents have their own copies now
    batch.save()
    return progress(batch)


def progress(batch):
    """(what is happening, done, out of) for the progress page."""
    if len(batch.pages) < batch.page_count:
        return 'pages', len(batch.pages), batch.page_count
    made = batch.docs.count()
    return 'docs', made, made + len(batch.groups)


def _make_doc(batch, doc, group, position):
    first = pdf.page_image(doc, group[0], pdf.QR_DPI)
    qr = pdf.read_qr(first)
    if not qr and len(group) > 1:
        qr = pdf.read_qr(pdf.page_image(doc, group[-1], pdf.QR_DPI))
    item = ScanDoc(batch=batch, position=position, pages=len(group), pdf=pdf.extract(doc, group),
                   thumb=pdf.thumbnail(first), qr_text='\n'.join(qr)[:4000])
    prefill(item)
    item.save()
    return item


# ---------- guessing the details ----------

def _our_tax_ids():
    return {b.tax_id: b for b in Book.objects.all()}


def prefill(item):
    """Fill what the QR code and the books tell us. Never overwrites what is already filled."""
    found = pdf.parse_qr(item.qr_text)
    item.mark = item.mark or found['mark']
    item.date = item.date or found['date']
    if item.amount is None:
        item.amount = found['amount']
    entry = Entry.objects.filter(mark=item.mark).select_related('book').first() if item.mark else None
    if entry:
        _from_entry(item, entry)
        return
    ours = _our_tax_ids()
    for afm in found['afms']:
        if afm in ours:
            item.book = item.book or ours[afm]
            continue
        supplier = Supplier.objects.filter(tax_id=afm).first()
        customer = Customer.objects.filter(tax_id=afm).first() if not supplier else None
        if supplier and not item.customer_id:
            item.supplier = item.supplier or supplier
            item.doc_type = item.doc_type or SUPPLIER
        elif customer and not item.supplier_id:
            item.customer = item.customer or customer
            item.doc_type = item.doc_type or SALES


def _from_entry(item, entry):
    item.entry = entry
    item.book = item.book or entry.book
    item.date = item.date or entry.date
    if item.amount is None:
        item.amount = entry.total
    item.document_no = item.document_no or entry.document
    item.doc_type = item.doc_type or (SALES if entry.kind == INCOME else SUPPLIER)
    if entry.supplier_id and not item.customer_id:
        item.supplier = item.supplier or entry.supplier
    elif entry.customer_id and not item.supplier_id:
        item.customer = item.customer or entry.customer
    item.party_name = item.party_name or entry.counterparty


def link_party(item, name):
    """Point the document at the client or supplier card with this name (or keep just the name)."""
    name = (name or '').strip()[:255]
    item.party_name, item.supplier, item.customer = name, None, None
    if not name:
        return
    kinds = [INCOME, EXPENSE] if item.doc_type == SALES else [EXPENSE, INCOME]
    for kind in kinds:
        pk = Matcher(kind).find(name)
        if pk:
            if kind == EXPENSE:
                item.supplier = Supplier.objects.get(pk=pk)
            else:
                item.customer = Customer.objects.get(pk=pk)
            return


def find_entry(item):
    """The book entry for this document: by ΜΑΡΚ, else the only entry with the same day, side and total."""
    if item.mark:
        e = Entry.objects.filter(mark=item.mark).first()
        if e:
            return e
    if not (item.date and item.amount is not None and item.doc_type):
        return None
    qs = Entry.objects.filter(date=item.date, kind=INCOME if item.doc_type == SALES else EXPENSE)
    if item.book_id:
        qs = qs.filter(book=item.book_id)
    hits = [e for e in qs[:200] if abs(e.total - item.amount) <= Decimal('0.01')]
    # same card first; an entry not linked to any card still counts if it is the only one that day
    same_party = [e for e in hits if (item.supplier_id and e.supplier_id == item.supplier_id)
                  or (item.customer_id and e.customer_id == item.customer_id)]
    if len(same_party) == 1:
        return same_party[0]
    unlinked = [e for e in hits if not e.supplier_id and not e.customer_id]
    return unlinked[0] if len(hits) == 1 and len(unlinked) == 1 else None


# ---------- naming and filing ----------

def _clean(text):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', ' ', text or '')
    return re.sub(r'\s+', ' ', text).strip()[:80]


def file_name(item):
    parts = [item.date.isoformat() if item.date else 'χωρίς-ημερομηνία', _clean(item.who) or 'χωρίς-όνομα']
    if item.amount is not None:
        parts.append(f'{item.amount:.2f}')
    if item.document_no:
        parts.append(_clean(item.document_no))
    return ' '.join(parts) + '.pdf'


def folder_parts(item):
    parts = [item.book.short_name] if item.book_id else []
    if item.date:
        parts += [str(item.date.year), f'{item.date.month:02d} {MONTHS[item.date.month - 1]}']
    parts.append(FOLDER_FOR_TYPE.get(item.doc_type, 'Άλλα'))
    return [_clean(p) for p in parts]


def file_in_drive(item, user):
    """Upload to Drive, link to the book entry, and drop the PDF from the database."""
    name, parts = file_name(item), folder_parts(item)
    folder = drive.folder_for(parts)
    file_id, url = drive.upload_pdf(name, bytes(item.pdf), folder)
    item.entry = item.entry or find_entry(item)
    if item.entry and not item.entry.drive_url:
        item.entry.drive_url = url
        item.entry.save(update_fields=['drive_url'])
    item.drive_file_id, item.drive_url, item.file_name = file_id, url, name
    item.folder_path = '/'.join([drive.ROOT_NAME] + parts)
    item.status, item.filed_at, item.filed_by = ScanDoc.FILED, timezone.now(), user
    item.pdf = None
    item.thumb = None
    item.save()
    return item

