"""Scan inbox pages: upload a scanned stack, check each document, file it in Google Drive."""
import io
import time
import zipfile
from datetime import date

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from books.models import Book
from core.utils import to_decimal
from tracker.models import Customer, Supplier
from tracker.roles import ADMIN, user_role
from tracker.stock import log_activity

from . import drive, pdf, processing
from .models import DOC_TYPES, ScanBatch, ScanDoc

UPLOAD_ERRORS = {
    'too_big': gettext_lazy('The file is larger than 60 MB. Scan in two parts, or at a lower resolution (200 dpi is enough).'),
    'not_pdf': gettext_lazy('This is not a PDF the app can read. In HP Smart choose "PDF" when saving the scan.'),
    'too_many': gettext_lazy('More than 300 pages. Upload the stack in two parts.'),
}
FILE_ROUND_SECONDS = 20


def _redirect_uri(request):
    return settings.GOOGLE_REDIRECT_URI or request.build_absolute_uri(reverse('scans:drive_callback'))


def inbox(request):
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if not upload:
            messages.error(request, _('Choose the scanned PDF first.'))
            return redirect('scans:inbox')
        try:
            batch = processing.new_batch(upload, request.user, request.POST.get('each_page') == '1')
        except ValueError as exc:
            messages.error(request, str(UPLOAD_ERRORS.get(str(exc), exc)))
            return redirect('scans:inbox')
        log_activity(request, 'scan_uploaded', batch.filename, reverse('scans:inbox'))
        return redirect('scans:batch', batch.id)

    docs = list(ScanDoc.objects.filter(status=ScanDoc.NEW).select_related('book', 'supplier', 'customer', 'entry'))
    for d in docs:
        d.suggested_entry = d.entry or processing.find_entry(d)
    return render(request, 'scans/inbox.html', {
        'docs': docs,
        'ready_count': sum(1 for d in docs if d.ready),
        'working': ScanBatch.objects.filter(done=False).order_by('-created_at').first(),
        'filed': ScanDoc.objects.filter(status=ScanDoc.FILED).select_related('supplier', 'customer', 'entry').order_by('-filed_at')[:15],
        'books': Book.objects.all(),
        'doc_types': DOC_TYPES,
        'supplier_names': Supplier.objects.order_by('name').values_list('name', flat=True),
        'customer_names': Customer.objects.order_by('name').values_list('name', flat=True),
        'drive_ok': drive.configured(),
        'drive_conn': drive.connection(),
        'is_admin': user_role(request.user) == ADMIN,
    })


def batch_view(request, batch_id):
    """Works on the stack for a few seconds per visit; the page reloads itself until it is done."""
    batch = get_object_or_404(ScanBatch, pk=batch_id)
    if batch.done:
        made = batch.docs.count()
        if made:
            messages.success(request, _('%(n)s documents are ready to check.') % {'n': made})
        else:
            messages.warning(request, _('No pages with print were found in this scan.'))
        return redirect('scans:inbox')
    if request.method == 'POST':
        try:
            processing.process_round(batch)
        except ValueError:
            batch.delete()
            messages.error(request, str(UPLOAD_ERRORS['not_pdf']))
            return redirect('scans:inbox')
        return redirect('scans:batch', batch.id)
    stage, done, total = processing.progress(batch)
    return render(request, 'scans/working.html', {
        'batch': batch, 'stage': stage, 'done': done, 'total': total,
        'percent': int(done * 100 / total) if total else 0})


@require_POST
def batch_cancel(request, batch_id):
    batch = get_object_or_404(ScanBatch, pk=batch_id, done=False)
    ScanDoc.objects.filter(batch=batch, status=ScanDoc.NEW).delete()
    batch.delete()
    messages.success(request, _('The upload was cancelled.'))
    return redirect('scans:inbox')


def _doc(doc_id, status=ScanDoc.NEW):
    return get_object_or_404(ScanDoc, pk=doc_id, status=status)


def doc_thumb(request, doc_id):
    d = _doc(doc_id)
    if not d.thumb:
        raise Http404
    resp = HttpResponse(bytes(d.thumb), content_type='image/jpeg')
    resp['Cache-Control'] = 'private, max-age=600'
    return resp


def doc_pdf(request, doc_id):
    d = _doc(doc_id)
    if not d.pdf:
        raise Http404
    resp = HttpResponse(bytes(d.pdf), content_type='application/pdf')
    resp['Content-Disposition'] = f'inline; filename="scan-{d.id}.pdf"'
    resp['Cache-Control'] = 'private, no-store'
    return resp


def _save_fields(request, d):
    post = request.POST
    d.doc_type = post.get('doc_type') if post.get('doc_type') in dict(DOC_TYPES) else ''
    d.book = Book.objects.filter(pk=post.get('book') or 0).first()
    d.date = parse_date(post.get('date') or '')
    d.amount = to_decimal(post.get('amount')) if (post.get('amount') or '').strip() else None
    d.document_no = (post.get('document_no') or '').strip()[:60]
    d.mark = ''.join(ch for ch in (post.get('mark') or '') if ch.isdigit())[:20]
    if (post.get('party') or '').strip() != (d.who or ''):
        processing.link_party(d, post.get('party'))
    if d.mark and not d.entry_id:
        processing.prefill(d)   # a ΜΑΡΚ typed by hand can bring the rest from the books
    elif d.entry_id and d.entry.mark and d.mark != d.entry.mark:
        d.entry = None
    d.save()


@require_POST
def doc_save(request, doc_id):
    d = _doc(doc_id)
    _save_fields(request, d)
    if request.POST.get('action') != 'file':
        messages.success(request, _('Saved.'))
        return redirect(reverse('scans:inbox') + f'#doc-{d.id}')
    if not d.ready:
        messages.error(request, _('Fill in the type, the date and the client or supplier before filing.'))
        return redirect(reverse('scans:inbox') + f'#doc-{d.id}')
    try:
        processing.file_in_drive(d, request.user)
    except drive.DriveError as exc:
        messages.error(request, _('Could not file in Google Drive: %(err)s') % {'err': exc})
        return redirect(reverse('scans:inbox') + f'#doc-{d.id}')
    log_activity(request, 'scan_filed', d.file_name, d.drive_url)
    messages.success(request, _('Filed in Google Drive: %(name)s') % {'name': d.file_name})
    return redirect('scans:inbox')


@require_POST
def file_ready(request):
    """File every document that has its details, until the time runs out."""
    started, filed, failed = time.monotonic(), 0, None
    for d in ScanDoc.objects.filter(status=ScanDoc.NEW).select_related('book', 'supplier', 'customer'):
        if not d.ready:
            continue
        if time.monotonic() - started > FILE_ROUND_SECONDS:
            messages.info(request, _('Press "File all ready" again to continue.'))
            break
        try:
            processing.file_in_drive(d, request.user)
            filed += 1
        except drive.DriveError as exc:
            failed = exc
            break
    if filed:
        log_activity(request, 'scan_filed', _('%(n)s documents') % {'n': filed}, reverse('scans:inbox'))
        messages.success(request, _('%(n)s documents filed in Google Drive.') % {'n': filed})
    if failed:
        messages.error(request, _('Could not file in Google Drive: %(err)s') % {'err': failed})
    return redirect('scans:inbox')


@require_POST
def doc_join(request, doc_id):
    """Put this document's pages after the previous one (when no blank sheet should have split them)."""
    d = _doc(doc_id)
    docs = list(ScanDoc.objects.filter(status=ScanDoc.NEW))
    i = next(i for i, x in enumerate(docs) if x.id == d.id)
    if i == 0:
        messages.error(request, _('There is no document before this one.'))
        return redirect('scans:inbox')
    prev = docs[i - 1]
    prev.pdf, prev.pages = pdf.join(bytes(prev.pdf), bytes(d.pdf))
    if not prev.qr_text and d.qr_text:
        prev.qr_text = d.qr_text
        processing.prefill(prev)
    prev.save()
    d.delete()
    messages.success(request, _('Joined with the previous document.'))
    return redirect(reverse('scans:inbox') + f'#doc-{prev.id}')


@require_POST
def doc_delete(request, doc_id):
    _doc(doc_id).delete()
    messages.success(request, _('Removed from the inbox.'))
    return redirect('scans:inbox')


def download_ready(request):
    """All documents that have their details, named and in their folders, as one ZIP
    (for when Google Drive is not connected: unzip into the Drive folder on the PC)."""
    docs = [d for d in ScanDoc.objects.filter(status=ScanDoc.NEW).select_related('book', 'supplier', 'customer') if d.ready]
    if not docs:
        messages.error(request, _('No document has its details filled in yet.'))
        return redirect('scans:inbox')
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_STORED) as z:
        used = set()
        for d in docs:
            path = '/'.join([drive.ROOT_NAME] + processing.folder_parts(d) + [processing.file_name(d)])
            base, n = path[:-4], 2
            while path in used:
                path, n = f'{base} ({n}).pdf', n + 1
            used.add(path)
            z.writestr(path, bytes(d.pdf))
    resp = HttpResponse(out.getvalue(), content_type='application/zip')
    resp['Content-Disposition'] = f'attachment; filename="scans-{date.today().isoformat()}.zip"'
    return resp


# ---------- Google Drive connection (Admin only) ----------

def _admin_only(request):
    return None if user_role(request.user) == ADMIN else HttpResponseForbidden(_('Only an admin can change this.'))


@require_POST
def drive_connect(request):
    if (denied := _admin_only(request)):
        return denied
    if not drive.configured():
        messages.error(request, _('Google Drive is not set up on the server yet.'))
        return redirect('scans:inbox')
    url, state = drive.auth_url(_redirect_uri(request))
    request.session['drive_oauth_state'] = state
    return redirect(url)


def drive_callback(request):
    if (denied := _admin_only(request)):
        return denied
    state = request.session.pop('drive_oauth_state', None)
    if not state or request.GET.get('state') != state:
        messages.error(request, _('The Google answer did not match. Try connecting again.'))
        return redirect('scans:inbox')
    if request.GET.get('error') or not request.GET.get('code'):
        messages.error(request, _('Google Drive was not connected.'))
        return redirect('scans:inbox')
    try:
        conn = drive.finish_connect(request.GET['code'], _redirect_uri(request), request.user)
    except drive.DriveError as exc:
        messages.error(request, _('Could not connect Google Drive: %(err)s') % {'err': exc})
        return redirect('scans:inbox')
    log_activity(request, 'drive_connected', conn.email, reverse('scans:inbox'))
    messages.success(request, _('Google Drive connected.'))
    return redirect('scans:inbox')


@require_POST
def drive_disconnect(request):
    if (denied := _admin_only(request)):
        return denied
    drive.disconnect()
    log_activity(request, 'drive_disconnected', '', reverse('scans:inbox'))
    messages.success(request, _('Google Drive disconnected.'))
    return redirect('scans:inbox')
