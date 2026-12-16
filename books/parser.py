"""Read a printed 'Βιβλίο εσόδων/εξόδων' Excel export (SoftOne layout).

Layout, top to bottom:
    title rows: 'Βιβλίο εσόδων/εξόδων 1/1/2025 - 31/12/2025', owner name, address, 'Α.Φ.Μ. :...  ΔΟΥ :...'
    'Έσοδα'  then a group row (ΠΩΛΗΣΕΙΣ / ΠΑΡΟΧΗ ...), a header row starting 'Ημερ/νία', data rows,
             and totals rows ('Σύνολα : ΕΔΡΑ', 'Σύνολα περιόδου', 'Γενικά σύνολα')
    'Έξοδα'  the same, with ΑΓΟΡΕΣ / ΔΑΠΑΝΕΣ columns

Columns differ per year, so they are mapped by name. An unknown column stops the import instead of
being guessed. The 'Γενικά σύνολα' row is used to check that every amount was read.
"""
import datetime
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from .models import EXPENSE, INCOME

CENT = Decimal('0.01')


class BookFileError(Exception):
    pass


def norm(text):
    """Upper case, no accents, no spaces: 'Λήψη Υπ' + 'ηρεσίων' -> 'ΛΗΨΗΥΠΗΡΕΣΙΩΝ'."""
    s = unicodedata.normalize('NFD', str(text or ''))
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn').upper()
    s = s.replace('ΠΩΛΗΣΙΕΣ', 'ΠΩΛΗΣΕΙΣ').replace('ΕΜΤ/ΤΩΝ', 'ΕΜΠ/ΤΩΝ').replace('ΕΝΔΙΚΟΙΝ', 'ΕΝΔΟΚΟΙΝ')
    return re.sub(r'\s+', '', s)


# (kind, words that must all appear in the column name) -> category. First match wins.
COLUMN_RULES = [
    (INCOME, ('ΠΑΡΟΧ',), 'SERVICES'),
    (INCOME, ('ΠΩΛΗΣ', 'ΛΙΑΝΙΚ'), 'SALES_RETAIL'),
    (INCOME, ('ΠΩΛΗΣ', 'ΕΕ'), 'SALES_EU'),
    (INCOME, ('ΠΩΛΗΣ',), 'SALES'),
    (EXPENSE, ('ΠΑΓΙ',), 'FIXED_ASSETS'),
    (EXPENSE, ('ΑΠΟΣΒΕΣ',), 'DEPRECIATION'),
    (EXPENSE, ('ΕΦΚΑ',), 'EFKA'),
    (EXPENSE, ('ΕΝΟΙΚ',), 'RENT'),
    (EXPENSE, ('ΕΝΔΟΚΟΙΝ',), 'PURCHASES_EU'),
    (EXPENSE, ('ΛΗΨΗΥΠ',), 'SERVICES_RECEIVED'),
    (EXPENSE, ('ΑΓΟΡ',), 'PURCHASES'),
    (EXPENSE, ('Μ.Δ.Ε.Φ',), 'EXPENSES_VAT'),
    (EXPENSE, ('Χ.Δ.Ε.Φ',), 'EXPENSES_NO_VAT'),
]
RATE_RE = re.compile(r'(\d{1,2})%')


def column_category(kind, group, header):
    """('ΠΩΛΗΣΕΙΣ', ' ΕΜΠ/ΤΩΝ 24%') -> ('SALES', 24). VAT column -> ('VAT', None). Unknown -> (None, None)."""
    label = norm(f'{group or ""}{header or ""}')
    if 'ΦΠΑ' in label:
        return 'VAT', None
    rate = RATE_RE.search(label)
    rate = int(rate.group(1)) if rate else None
    for rule_kind, words, category in COLUMN_RULES:
        if rule_kind == kind and all(w in label for w in words):
            return category, rate
    return None, None


def to_amount(value):
    if value in (None, ''):
        return None
    if isinstance(value, (int, float)):
        number = Decimal(str(value))
    else:
        text = str(value).strip().replace('.', '').replace(',', '.')
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
    number = number.quantize(CENT)
    return number if number else None


def _text(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _header(rows):
    """Owner name, ΑΦΜ, ΔΟΥ, address and the year from the title rows."""
    info = {'owner_name': '', 'tax_id': '', 'tax_office': '', 'address': '', 'year': None}
    for row in rows[:6]:
        cell = _text(row[0] if row else '')
        if not cell:
            continue
        m = re.search(r'Α\.?Φ\.?Μ\.?\s*:?\s*(\d{9})', cell)
        if m:
            info['tax_id'] = m.group(1)
            d = re.search(r'ΔΟΥ\s*:?\s*(.+)$', cell)
            info['tax_office'] = d.group(1).strip() if d else ''
            continue
        m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{4})\s*-\s*\d{1,2}/\d{1,2}/(\d{4})', cell)
        if m and 'ΒΙΒΛΙΟ' in norm(cell):
            info['year'] = int(m.group(4))
            continue
        if not info['owner_name'] and 'ΒΙΒΛΙΟ' not in norm(cell):
            info['owner_name'] = cell.split(',')[0].strip()
        elif info['owner_name'] and not info['address'] and 'ΗΜΕΡΟΜΗΝΙΑ' not in norm(cell):
            info['address'] = cell
    if not info['tax_id']:
        raise BookFileError("This doesn't look like a Βιβλίο εσόδων/εξόδων export: no ΑΦΜ in the title rows.")
    return info


def read_rows(path):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:
        raise BookFileError(f"Can't open the Excel file: {e}") from None
    try:
        return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    finally:
        wb.close()


BRANCH_TOTAL_DOCUMENT = 'ΣΥΝΟΛΟ ΕΤΟΥΣ'


def _line_amounts(columns, row, sums):
    lines, vat = [], Decimal('0.00')
    for i, (category, rate, display) in columns.items():
        amount = to_amount(row[i] if i < len(row) else None)
        if amount is None:
            continue
        sums[i] = sums.get(i, Decimal('0.00')) + amount
        if category == 'VAT':
            vat += amount
        else:
            lines.append({'category': category, 'vat_rate': rate, 'net': amount, 'column': display})
    return lines, vat


def parse_book(rows, filename=''):
    """Return {'header': {...}, 'entries': [...], 'checks': [...]} or raise BookFileError.

    Some years of the SoftOne export leave out the rows of the branch (ΥΠΟΚΑΤΑΣΤΗΜΑ) and only print
    their totals ('Σύνολα περιόδου : ΥΠΟΚΑΤΑΣΤΗΜΑ'). Those totals become one entry dated 31/12,
    marked as a year total, so the year adds up to the book.
    """
    header = _header(rows)
    entries, checks = [], []
    kind, group_row, columns = None, None, None
    sums, general, branches_seen = {}, None, set()

    def finish_section():
        if columns is None or general is None:
            return
        for i, (category, rate, display) in columns.items():
            expected = to_amount(general[i] if i < len(general) else None) or Decimal('0.00')
            got = sums.get(i, Decimal('0.00'))
            checks.append({'kind': kind, 'column': display, 'expected': expected, 'read': got,
                           'ok': abs(expected - got) < CENT})

    for number, row in enumerate(rows, 1):
        row = list(row) + [None] * 4
        first = row[0]
        label = norm(first) if isinstance(first, str) else ''

        if label in ('ΕΣΟΔΑ', 'ΕΞΟΔΑ'):
            finish_section()
            kind = INCOME if label == 'ΕΣΟΔΑ' else EXPENSE
            group_row, columns, sums, general, branches_seen = None, None, {}, None, set()
            continue
        if kind is None:
            continue
        if first is None and columns is None and any(isinstance(c, str) and c.strip() for c in row[4:]):
            group_row = row
            continue
        if label.startswith('ΗΜΕΡ'):
            columns = {}
            unknown = []
            for i, title in enumerate(row[4:], 4):
                if not title:
                    continue
                group = group_row[i] if group_row and i < len(group_row) else ''
                category, rate = column_category(kind, group, title)
                display = _text(f'{group or ""} {title}')
                if category is None:
                    unknown.append(display)
                columns[i] = (category, rate, display[:80])
            if unknown:
                raise BookFileError(
                    f"{filename}: unknown column(s) {', '.join(unknown)} in the "
                    f"{'income' if kind == INCOME else 'expenses'} part. Nothing was imported.")
            continue
        if columns is None:
            continue

        if isinstance(first, (datetime.datetime, datetime.date)):
            date = first.date() if isinstance(first, datetime.datetime) else first
            lines, vat = _line_amounts(columns, row, sums)
            if not lines and not vat:
                continue
            branch = _text(row[3])[:40]
            branches_seen.add(norm(branch))
            entries.append({
                'kind': kind, 'date': date, 'document': _text(row[1])[:60],
                'counterparty': _text(row[2])[:255], 'branch': branch,
                'lines': lines, 'vat': vat, 'row': number,
            })
            continue

        if label.startswith('ΓΕΝΙΚΑΣΥΝΟΛΑ'):
            general = row
            continue

        # 'Σύνολα περιόδου : ΥΠΟΚΑΤΑΣΤΗΜΑ' with no rows of that branch in the file -> one year-total entry
        if label.startswith('ΣΥΝΟΛΑΠΕΡΙΟΔΟΥ:'):
            branch = _text(str(first).split(':', 1)[1])[:40]
            if norm(branch) in branches_seen or not header['year']:
                continue
            lines, vat = _line_amounts(columns, row, sums)
            if lines or vat:
                entries.append({
                    'kind': kind, 'date': datetime.date(header['year'], 12, 31),
                    'document': BRANCH_TOTAL_DOCUMENT,
                    'counterparty': f'{branch}: σύνολο έτους (οι γραμμές λείπουν από το αρχείο)',
                    'branch': branch, 'lines': lines, 'vat': vat, 'row': number, 'year_total': True,
                })

    finish_section()
    if not entries:
        raise BookFileError(f"{filename}: no entries found.")
    return {'header': header, 'entries': entries, 'checks': checks}
