import datetime
import io
import zipfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from books.models import EXPENSE, Book, Entry
from tracker.models import Customer, Supplier
from tracker.roles import ADMIN, OFFICE, TECHNICIAN, set_role

from . import drive, pdf, processing
from . import testdata as t
from .models import SALES, SUPPLIER, DriveConnection, ScanBatch, ScanDoc

QR = 'https://www1.aade.gr/myweb/q1.php?mark=400001234567890&afm=094012348&date=2026-12-03&total=434.00'


def stack_pdf(layout):
    """layout like 'T Q B T T B' : T text page, Q text page with the QR, B blank sheet."""
    pages = []
    for i, k in enumerate(layout.split()):
        pages.append(t.page('blank' if k == 'B' else 'text', qr=QR if k == 'Q' else None, seed=i))
    return t.stack(pages)


def run(batch):
    for _i in range(50):
        if batch.done:
            return
        processing.process_round(batch)
        batch.refresh_from_db()
    raise AssertionError('batch did not finish')


class SplittingTests(TestCase):
    def test_blank_sheets_split_the_stack_and_are_dropped(self):
        doc = pdf.open_pdf(stack_pdf('T T B Q B B T B'))
        info = [{'blank': pdf.is_blank(pdf.page_image(doc, i, pdf.BLANK_DPI))} for i in range(len(doc))]
        self.assertEqual([p['blank'] for p in info], [False, False, True, False, True, True, False, True])
        self.assertEqual(pdf.group_pages(info), [[0, 1], [3], [6]])
        self.assertEqual(pdf.group_pages(info, each_page_separate=True), [[0], [1], [3], [6]])

    def test_qr_is_read_and_understood(self):
        doc = pdf.open_pdf(stack_pdf('Q'))
        texts = pdf.read_qr(pdf.page_image(doc, 0, pdf.QR_DPI))
        self.assertEqual(texts, [QR])
        found = pdf.parse_qr(texts[0])
        self.assertEqual(found['mark'], '400001234567890')
        self.assertEqual(found['afms'], ['094012348'])
        self.assertEqual(found['date'], datetime.date(2026, 12, 3))
        self.assertEqual(found['amount'], Decimal('434.00'))

    def test_placeholder_afm_is_ignored(self):
        self.assertTrue(pdf.valid_afm('094012348'))
        self.assertFalse(pdf.valid_afm('999999999'))
        self.assertEqual(pdf.parse_qr('https://x.gr/?afm=999999999')['afms'], [])

    def test_parse_qr_without_data_finds_nothing(self):
        found = pdf.parse_qr('https://e-invoice.example.gr/v/AB12CD')
        self.assertEqual((found['mark'], found['afms'], found['date'], found['amount']), ('', [], None, None))
        self.assertEqual(found['url'], 'https://e-invoice.example.gr/v/AB12CD')


class InboxTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('giorgos', password='x')
        set_role(self.admin, ADMIN)
        self.office = User.objects.create_user('thanasis', password='x')
        set_role(self.office, OFFICE)
        self.book = Book.objects.create(tax_id='111111111', owner_name='ΘΑΝΑΣΗΣ', short_name='Θανάσης')
        self.supplier = Supplier.objects.create(name='BLUE STAR FERRIES', tax_id='094012348')
        self.client.force_login(self.office)

    def upload(self, layout, **extra):
        f = SimpleUploadedFile('scan.pdf', stack_pdf(layout), content_type='application/pdf')
        return self.client.post(reverse('scans:inbox'), {'file': f, **extra})

    def test_upload_splits_in_rounds_and_fills_details_from_the_qr(self):
        r = self.upload('Q T B T B')
        batch = ScanBatch.objects.get()
        self.assertRedirects(r, reverse('scans:batch', args=[batch.id]), fetch_redirect_response=False)
        # tiny rounds, like on the slow live server
        with mock.patch.object(processing, 'ROUND_SECONDS', 0):
            for _i in range(20):
                batch.refresh_from_db()
                if batch.done:
                    break
                self.client.post(reverse('scans:batch', args=[batch.id]))
        batch.refresh_from_db()
        self.assertTrue(batch.done)
        self.assertEqual(bytes(batch.pdf), b'')  # the stack itself is not kept
        first, second = ScanDoc.objects.order_by('position')
        self.assertEqual((first.pages, second.pages), (2, 1))
        self.assertEqual(first.mark, '400001234567890')
        self.assertEqual((first.supplier, first.doc_type, first.date, first.amount),
                         (self.supplier, SUPPLIER, datetime.date(2026, 12, 3), Decimal('434.00')))
        self.assertTrue(first.ready)
        self.assertFalse(second.ready)
        r = self.client.get(reverse('scans:inbox'))
        self.assertContains(r, 'BLUE STAR FERRIES')
        self.assertEqual(r.context['nav_counts']['scans_waiting'], 2)

    def test_each_page_its_own_document(self):
        self.upload('T T T', each_page='1')
        run(ScanBatch.objects.get())
        self.assertEqual(ScanDoc.objects.count(), 3)

    def test_mark_from_qr_links_the_book_entry(self):
        entry = Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2026, 12, 3), document='ΤΔΑ5',
                                     counterparty='BLUE STAR FERRIES', supplier=self.supplier,
                                     net_amount=Decimal('350'), vat_amount=Decimal('84'), mark='400001234567890')
        self.upload('Q')
        run(ScanBatch.objects.get())
        d = ScanDoc.objects.get()
        self.assertEqual((d.entry, d.book, d.document_no), (entry, self.book, 'ΤΔΑ5'))

    def test_not_a_pdf_is_refused(self):
        f = SimpleUploadedFile('scan.pdf', b'<html>hello</html>', content_type='application/pdf')
        self.client.post(reverse('scans:inbox'), {'file': f})
        self.assertFalse(ScanBatch.objects.exists())

    def test_technician_cannot_open_the_inbox(self):
        tech = User.objects.create_user('nikos', password='x')
        set_role(tech, TECHNICIAN)
        self.client.force_login(tech)
        self.assertEqual(self.client.get(reverse('scans:inbox')).status_code, 302)
        self.upload('T')
        self.assertFalse(ScanBatch.objects.exists())

    def _doc(self, **fields):
        self.upload('T')
        run(ScanBatch.objects.get())
        d = ScanDoc.objects.get()
        for k, v in fields.items():
            setattr(d, k, v)
        d.save()
        return d

    def test_save_links_the_card_by_name_and_finds_the_entry_by_total(self):
        Customer.objects.create(name='ATTICA GROUP')
        entry = Entry.objects.create(book=self.book, kind='IN', date=datetime.date(2026, 11, 5),
                                     counterparty='ATTICA GROUP', net_amount=Decimal('100'), vat_amount=Decimal('24'))
        d = self._doc()
        self.client.post(reverse('scans:save', args=[d.id]), {
            'doc_type': SALES, 'book': self.book.id, 'date': '2026-11-05', 'party': 'attica group',
            'amount': '124,00', 'action': 'save'})
        d.refresh_from_db()
        self.assertEqual(d.customer.name, 'ATTICA GROUP')
        self.assertEqual(processing.find_entry(d), entry)

    def test_filing_uploads_names_links_and_frees_the_database(self):
        DriveConnection.objects.create(refresh_token='r', connected_by=self.admin)
        entry = Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2026, 12, 3),
                                     supplier=self.supplier, net_amount=Decimal('350'), vat_amount=Decimal('84'))
        d = self._doc()
        with mock.patch.object(drive, 'folder_for', return_value='F1') as folder, \
                mock.patch.object(drive, 'upload_pdf', return_value=('ID1', 'https://drive.google.com/file/d/ID1/view')) as up:
            self.client.post(reverse('scans:save', args=[d.id]), {
                'doc_type': SUPPLIER, 'book': self.book.id, 'date': '2026-12-03', 'party': 'BLUE STAR FERRIES',
                'amount': '434', 'document_no': 'ΤΔΑ/5', 'action': 'file'})
        folder.assert_called_once_with(['Θανάσης', '2026', '12 Δεκέμβριος', 'Προμηθευτές'])
        name, data, folder_id = up.call_args[0]
        self.assertEqual(name, '2026-12-03 BLUE STAR FERRIES 434.00 ΤΔΑ 5.pdf')
        self.assertTrue(data.startswith(b'%PDF'))
        d.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual((d.status, d.pdf, d.entry), (ScanDoc.FILED, None, entry))
        self.assertEqual(entry.drive_url, 'https://drive.google.com/file/d/ID1/view')

    def test_cannot_file_without_details(self):
        DriveConnection.objects.create(refresh_token='r')
        d = self._doc()
        with mock.patch.object(drive, 'upload_pdf') as up:
            self.client.post(reverse('scans:save', args=[d.id]), {'action': 'file'})
        up.assert_not_called()
        d.refresh_from_db()
        self.assertEqual(d.status, ScanDoc.NEW)

    def test_join_with_the_one_above(self):
        self.upload('T B T T B T')
        run(ScanBatch.objects.get())
        a, b, c = ScanDoc.objects.order_by('position')
        self.client.post(reverse('scans:join', args=[b.id]))
        a.refresh_from_db()
        self.assertEqual(a.pages, 3)
        self.assertEqual(len(pdf.open_pdf(bytes(a.pdf))), 3)
        self.assertFalse(ScanDoc.objects.filter(pk=b.id).exists())

    def test_zip_has_named_files_in_folders(self):
        d = self._doc(doc_type=SUPPLIER, date=datetime.date(2026, 12, 3), supplier=self.supplier, amount=Decimal('434'))
        r = self.client.get(reverse('scans:download'))
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        self.assertEqual(names, ['Marine Specials - Σαρώσεις/2026/12 Δεκέμβριος/Προμηθευτές/2026-12-03 BLUE STAR FERRIES 434.00.pdf'])
        self.assertEqual(d.status, ScanDoc.NEW)

    @override_settings(GOOGLE_CLIENT_ID='cid', GOOGLE_CLIENT_SECRET='sec')
    def test_only_admin_connects_drive_and_the_answer_must_match(self):
        self.assertEqual(self.client.post(reverse('scans:drive_connect')).status_code, 403)
        self.client.force_login(self.admin)
        r = self.client.post(reverse('scans:drive_connect'))
        self.assertTrue(r['Location'].startswith(drive.AUTH_URL))
        self.assertIn('drive.file', r['Location'])
        with mock.patch.object(drive, 'finish_connect') as finish:
            self.client.get(reverse('scans:drive_callback'), {'state': 'wrong', 'code': 'c'})
        finish.assert_not_called()


class DriveClientTests(TestCase):
    def test_folders_are_made_once_and_upload_is_a_pdf_in_the_folder(self):
        DriveConnection.objects.create(refresh_token='r')
        calls = []

        def fake(url, data=None, headers=None, method=None):
            calls.append((url, data, headers or {}, method))
            if 'oauth2' in url:
                return {'access_token': 'tok', 'expires_in': 3600}
            if '/files?q=' in url or 'files?q' in url:
                return {'files': []}
            if 'upload' in url:
                return {'id': 'PDF1', 'webViewLink': 'https://drive.google.com/file/d/PDF1/view'}
            return {'id': f'FOLDER{len(calls)}'}

        from django.core.cache import cache
        cache.delete(drive.TOKEN_CACHE_KEY)
        with mock.patch.object(drive, '_request', side_effect=fake):
            first = drive.folder_for(['2026', '12 Δεκέμβριος'])
            n = len(calls)
            self.assertEqual(drive.folder_for(['2026', '12 Δεκέμβριος']), first)
            self.assertEqual(len(calls), n)  # known folders are not asked for again
            file_id, url = drive.upload_pdf('a.pdf', b'%PDF-1.4 x', first)
        self.assertEqual((file_id, url), ('PDF1', 'https://drive.google.com/file/d/PDF1/view'))
        upload = calls[-1]
        self.assertEqual(upload[2]['Authorization'], 'Bearer tok')
        self.assertIn(f'"parents": ["{first}"]'.encode(), upload[1])
        self.assertIn(b'%PDF-1.4 x', upload[1])
