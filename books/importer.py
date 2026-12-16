"""Save parsed books to the database. Safe to run again: rows already imported are skipped."""
import hashlib
from collections import Counter

from django.db import transaction

from .linking import apply_party_list, link_entries, parse_party_list, plan_party_list
from .models import INCOME, Book, Entry, EntryLine
from .parser import BookFileError, norm, parse_book, read_rows


def _name_key(name):
    return norm(name).replace('.', '').replace(',', '')


def row_keys(tax_id, entries):
    """A fingerprint per row. Identical rows in one file get #2, #3 so none is lost."""
    seen = Counter()
    keys = []
    for e in entries:
        parts = [tax_id, e['kind'], e['date'].isoformat(), e['document'], _name_key(e['counterparty']), str(e['vat'])]
        parts += sorted(f"{line['category']}:{line['vat_rate']}:{line['net']}" for line in e['lines'])
        base = hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:60]
        seen[base] += 1
        keys.append(base if seen[base] == 1 else f'{base[:58]}#{seen[base]}')
    return keys


def plan_file(path, filename=''):
    """Read one book file and work out what importing it would do. Doesn't write anything."""
    return plan_book(read_rows(path), filename)


def plan_book(rows, filename=''):
    parsed = parse_book(rows, filename)
    header, entries = parsed['header'], parsed['entries']
    keys = row_keys(header['tax_id'], entries)
    existing = set(Entry.objects.filter(import_key__in=keys).values_list('import_key', flat=True))
    new = [(k, e) for k, e in zip(keys, entries) if k not in existing]
    failed = [c for c in parsed['checks'] if not c['ok']]
    return {
        'filename': filename, 'header': header, 'checks': parsed['checks'], 'failed_checks': failed,
        'n_rows': len(entries), 'n_new': len(new), 'n_existing': len(entries) - len(new),
        'income': sum(sum(line['net'] for line in e['lines']) for e in entries if e['kind'] == INCOME),
        'expenses': sum(sum(line['net'] for line in e['lines']) for e in entries if e['kind'] != INCOME),
        'new': new,
    }


@transaction.atomic
def apply_plan(plan, user=None):
    """Write the new rows of a planned file. Returns how many entries were added."""
    if plan['failed_checks']:
        raise ValueError('totals check failed')
    h = plan['header']
    first_name = h['owner_name'].split()[-1].title() if h['owner_name'] else h['tax_id']
    if first_name.endswith('σ'):
        first_name = first_name[:-1] + 'ς'
    book, created = Book.objects.get_or_create(tax_id=h['tax_id'], defaults={
        'owner_name': h['owner_name'], 'short_name': first_name,
        'tax_office': h['tax_office'], 'address': h['address']})
    new_ids = []
    for key, e in plan['new']:
        entry = Entry.objects.create(
            book=book, kind=e['kind'], date=e['date'], document=e['document'],
            counterparty=e['counterparty'], branch=e['branch'], vat_amount=e['vat'],
            net_amount=sum((line['net'] for line in e['lines']), 0),
            source='IMPORT', import_key=key, created_by=user)
        EntryLine.objects.bulk_create([EntryLine(entry=entry, **line) for line in e['lines']])
        new_ids.append(entry.pk)
    link_entries(Entry.objects.filter(pk__in=new_ids))
    return len(new_ids)


def plan_files(files):
    """Plan many files: [(path, shown name)] -> {'books': [book plans], 'lists': [client/supplier list plans],
    'errors': [text]}. Client and supplier lists are planned together per kind, so a company that is in
    both books' lists gets one card."""
    books, errors, list_rows = [], [], {}
    for path, name in files:
        try:
            rows = read_rows(path)
            parsed = parse_party_list(rows)
            if parsed:
                list_rows.setdefault(parsed['kind'], []).extend(parsed['rows'])
                continue
            books.append(plan_book(rows, name))
        except BookFileError as e:
            errors.append(f'{name}: {e}' if name not in str(e) else str(e))
    lists = [plan_party_list(kind, rows) for kind, rows in sorted(list_rows.items())]
    return {'books': books, 'lists': lists, 'errors': errors}


@transaction.atomic
def apply_files(plan, user=None):
    """Lists first (so book lines find the full company details), then the books, then link what is left.
    Returns {'entries', 'cards_new', 'cards_updated', 'linked'}."""
    result = {'entries': 0, 'cards_new': 0, 'cards_updated': 0}
    for p in plan['lists']:
        created, updated = apply_party_list(p)
        result['cards_new'] += created
        result['cards_updated'] += updated
    for p in plan['books']:
        if not p['failed_checks']:
            result['entries'] += apply_plan(p, user)
    linked, created = link_entries()
    result['cards_new'] += created
    result['linked'] = linked
    return result
