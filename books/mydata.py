"""Talking to AADE's myDATA REST API and reading its answers.

Two calls are used, both with the business's own API codes (headers aade-user-id and
ocp-apim-subscription-key):
- RequestTransmittedDocs: documents the business issued (its sales),
- RequestDocs: documents others issued to it (its purchases).
Both answer with XML pages; a continuationToken means there is another page."""
import html
import re
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings

ENDPOINTS = {'SALES': 'RequestTransmittedDocs', 'PURCHASES': 'RequestDocs'}
TIMEOUT = 20   # the live server ends a request after 30 s

GREEK_TO_LATIN = {
    'Α': 'A', 'Β': 'V', 'Γ': 'G', 'Δ': 'D', 'Ε': 'E', 'Ζ': 'Z', 'Η': 'I', 'Θ': 'TH', 'Ι': 'I', 'Κ': 'K',
    'Λ': 'L', 'Μ': 'M', 'Ν': 'N', 'Ξ': 'X', 'Ο': 'O', 'Π': 'P', 'Ρ': 'R', 'Σ': 'S', 'Τ': 'T', 'Υ': 'Y',
    'Φ': 'F', 'Χ': 'CH', 'Ψ': 'PS', 'Ω': 'O',
}


class MyDataError(Exception):
    pass


class RateLimited(MyDataError):
    """myDATA allows only so many calls a minute; it says how long to wait."""

    def __init__(self, seconds):
        super().__init__(f'myDATA asks to wait {seconds} seconds.')
        self.seconds = seconds


def plain(text):
    """Upper case, no accents."""
    text = unicodedata.normalize('NFD', (text or '').upper())
    return ''.join(c for c in text if unicodedata.category(c) != 'Mn')


def account_name(book):
    """Θανάσης -> THANASIS: the <NAME> part of the book's MYDATA_<NAME>_USER / _KEY settings."""
    return ''.join(GREEK_TO_LATIN.get(c, c) for c in plain(book.short_name) if c.isalnum())


def codes_for(book):
    user, key = settings.MYDATA_ACCOUNTS.get(account_name(book), ('', ''))
    return (user, key) if user and key else None


def fetch_page(codes, direction, date_from, date_to, cont=None):
    """One page of documents, as raw XML bytes."""
    params = {'mark': '0', 'dateFrom': date_from.strftime('%d/%m/%Y'), 'dateTo': date_to.strftime('%d/%m/%Y')}
    if cont:
        params['nextPartitionKey'], params['nextRowKey'] = cont
    url = settings.MYDATA_URL + ENDPOINTS[direction] + '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={'aade-user-id': codes[0], 'ocp-apim-subscription-key': codes[1]})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            found = re.search(r'(\d+) second', exc.read()[:300].decode('utf-8', 'replace'))
            raise RateLimited(int(found.group(1)) + 2 if found else 65) from exc
        if exc.code in (401, 403):
            raise MyDataError('myDATA refused the API codes (check the user name and the key).') from exc
        raise MyDataError(f'myDATA answered {exc.code}: {exc.read()[:200].decode("utf-8", "replace")}') from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise MyDataError(f'Could not reach myDATA: {exc}') from exc


# ---------- reading the XML ----------

def _local(tag):
    return tag.split('}', 1)[-1]


def _child(el, name):
    if el is None:
        return None
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _text(el, *path):
    for name in path:
        el = _child(el, name)
    return (el.text or '').strip() if el is not None and el.text else ''


def _dec(text):
    try:
        return Decimal(text) if text else None
    except InvalidOperation:
        return None


def _money(text):
    value = _dec(text)
    return value.quantize(Decimal('0.01')) if value is not None else Decimal('0.00')


def parse(body):
    """-> (documents, cancelled marks, continuation token or None). Each document is a dict."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise MyDataError(f'myDATA sent something that is not XML: {exc}') from exc
    docs, cancelled, cont = [], [], None
    for el in root.iter():
        name = _local(el.tag)
        if name == 'invoice':
            doc = _invoice(el)
            if doc:
                docs.append(doc)
        elif name == 'cancelledInvoice':
            mark = _text(el, 'invoiceMark')
            if mark:
                cancelled.append(mark)
        elif name == 'continuationToken':
            pk, rk = _text(el, 'nextPartitionKey'), _text(el, 'nextRowKey')
            if pk or rk:
                cont = (pk, rk)
    return docs, cancelled, cont


def _party(el):
    # some providers escape names twice ('SAIL &amp; SOLAR'): undo what is left after the XML reader
    return {'vat': _text(el, 'vatNumber'), 'name': ' '.join(html.unescape(_text(el, 'name')).split())}


def _invoice(el):
    mark = _text(el, 'mark')
    header = _child(el, 'invoiceHeader')
    try:
        issued = date.fromisoformat(_text(header, 'issueDate'))
    except ValueError:
        return None
    if not mark:
        return None
    lines = []
    for d in el:
        if _local(d.tag) != 'invoiceDetails':
            continue
        cls = _child(d, 'incomeClassification')
        lines.append({
            'line_no': int(_text(d, 'lineNumber') or 0),
            'item_code': _text(d, 'itemCode')[:100],
            'description': ' '.join(html.unescape(_text(d, 'itemDescr')).split())[:300],
            'quantity': _dec(_text(d, 'quantity')),
            'net': _money(_text(d, 'netValue')),
            'vat': _money(_text(d, 'vatAmount')),
            'vat_category': _text(d, 'vatCategory'),
            'income_type': _text(cls, 'classificationType'),
            'income_category': _text(cls, 'classificationCategory'),
        })
    summary = _child(el, 'invoiceSummary')
    return {
        'mark': mark,
        'issuer': _party(_child(el, 'issuer')),
        'counterpart': _party(_child(el, 'counterpart')),
        'type': _text(header, 'invoiceType'),
        'series': _text(header, 'series')[:50],
        'number': _text(header, 'aa')[:50],
        'date': issued,
        'currency': _text(header, 'currency') or 'EUR',
        'net': _money(_text(summary, 'totalNetValue')),
        'vat': _money(_text(summary, 'totalVatAmount')),
        'gross': _money(_text(summary, 'totalGrossValue')),
        'pdf_url': _text(el, 'downloadingInvoiceUrl')[:500],
        'lines': lines,
    }
