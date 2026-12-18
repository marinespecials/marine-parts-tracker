"""Reading a scanned stack: find blank separator sheets, read QR codes, cut the PDF into documents.

Uses pdfium (the PDF engine of Chrome) to draw pages and zxing-cpp to read QR codes; both are small
pre-built libraries that work on Windows and on Render."""
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation

import pypdfium2 as pdfium
from PIL import Image, ImageOps

BLANK_DPI = 40          # enough to tell a blank sheet from a page with print
QR_DPI = 150            # QR codes on invoices are small; this reads them reliably
THUMB_WIDTH = 360
DARK = 150              # grey level below which a pixel counts as ink
BLANK_INK_RATIO = 0.003  # less ink than this (after trimming the edges) = blank sheet


def open_pdf(data):
    """Return the document, or raise ValueError if it is not a PDF we can read."""
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise ValueError(str(exc)) from exc


def page_image(doc, index, dpi):
    page = doc[index]
    try:
        return page.render(scale=dpi / 72, grayscale=True).to_pil().convert('L')
    finally:
        page.close()


def is_blank(img):
    """A separator sheet: almost no ink once the edges (where scanners leave shadows) are cut off."""
    w, h = img.size
    mx, my = int(w * 0.07), int(h * 0.07)
    inner = img.crop((mx, my, w - mx, h - my))
    hist = inner.histogram()
    ink = sum(hist[:DARK])
    return ink / max(1, inner.size[0] * inner.size[1]) < BLANK_INK_RATIO


def read_qr(img):
    """Texts of the QR codes on a page (usually zero or one)."""
    import zxingcpp
    try:
        found = zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode)
    except Exception:  # a damaged page must not stop the whole stack
        return []
    return [b.text for b in found if b.text]


def thumbnail(img):
    img = img.convert('L')
    if img.width > THUMB_WIDTH:
        img = img.resize((THUMB_WIDTH, round(img.height * THUMB_WIDTH / img.width)))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=70, optimize=True)
    return out.getvalue()


def group_pages(pages, each_page_separate=False):
    """pages: list of {'blank': bool}. Returns the documents as lists of page indexes.
    Blank sheets separate documents and are dropped; with each_page_separate every page is a document."""
    docs, current = [], []
    for i, p in enumerate(pages):
        if p.get('blank'):
            if current:
                docs.append(current)
            current = []
        elif each_page_separate:
            docs.append([i])
        else:
            current.append(i)
    if current:
        docs.append(current)
    return docs


def extract(doc, indexes):
    """A new PDF with only the given pages (0-based) of doc."""
    new = pdfium.PdfDocument.new()
    try:
        new.import_pages(doc, list(indexes))
        out = io.BytesIO()
        new.save(out)
        return out.getvalue()
    finally:
        new.close()


def join(first, second):
    """Two PDFs (bytes) one after the other."""
    a, b = open_pdf(first), open_pdf(second)
    try:
        a.import_pages(b)
        out = io.BytesIO()
        a.save(out)
        return out.getvalue(), len(a)
    finally:
        b.close()
        a.close()


# ---------- what a Greek invoice QR code can tell us ----------
# The QR on a myDATA invoice is usually a link to the invoice at the issuing provider or at AADE.
# What it contains varies by provider, so this only picks up what is clearly there.

MARK_RE = re.compile(r'(?<!\d)(\d{15})(?!\d)')
AFM_PARAM_RE = re.compile(r'(?:afm|vat|vatnumber|issuer|issuervat|counterpart|counterpartvat|tin)[a-z_]*=(?:EL|GR)?(\d{9})(?!\d)', re.I)
AFM_RE = re.compile(r'(?<!\d)(?:EL|GR)?(\d{9})(?!\d)')
ISO_DATE_RE = re.compile(r'(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)')
GR_DATE_RE = re.compile(r'(?<!\d)(\d\d)[/.](\d\d)[/.](20\d\d)(?!\d)')
AMOUNT_RE = re.compile(r'(?:total|totalvalue|gross|grossvalue|amount|poso|synolo)[a-z_]*=([0-9]+(?:[.,][0-9]{1,2})?)', re.I)
MARK_PARAM_RE = re.compile(r'mark=(\d{15})', re.I)


def valid_afm(afm):
    """A real Greek ΑΦΜ passes its check digit; placeholders like 999999999 or 000000000 do not."""
    if len(afm) != 9 or not afm.isdigit() or afm == '000000000':
        return False
    total = sum(int(d) * 2 ** (8 - i) for i, d in enumerate(afm[:8]))
    return total % 11 % 10 == int(afm[8])


def parse_qr(text):
    """{'mark', 'afms', 'date', 'amount', 'url'} from a QR text; missing values are empty."""
    text = text or ''
    found = {'mark': '', 'afms': [], 'date': None, 'amount': None, 'url': ''}
    if text.startswith(('http://', 'https://')):
        found['url'] = text.split()[0][:500]
    m = MARK_PARAM_RE.search(text) or MARK_RE.search(text)
    if m:
        found['mark'] = m.group(1)
    afms = AFM_PARAM_RE.findall(text) or AFM_RE.findall(text)
    found['afms'] = [a for a in dict.fromkeys(afms) if valid_afm(a)]
    for rx, order in ((ISO_DATE_RE, (0, 1, 2)), (GR_DATE_RE, (2, 1, 0))):
        m = rx.search(text)
        if m:
            g = m.groups()
            try:
                found['date'] = date(int(g[order[0]]), int(g[order[1]]), int(g[order[2]]))
                break
            except ValueError:
                pass
    m = AMOUNT_RE.search(text)
    if m:
        try:
            found['amount'] = Decimal(m.group(1).replace(',', '.'))
        except InvalidOperation:
            pass
    return found
