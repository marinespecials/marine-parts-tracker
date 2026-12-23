import datetime
import io
from decimal import Decimal

import openpyxl
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from tracker.models import Customer
from tracker.roles import TECHNICIAN, set_role

from .importer import apply_plan, plan_file
from .models import EXPENSE, INCOME, Book, Entry
from .parser import BookFileError, column_category, parse_book

D = datetime.datetime


def book_rows(income_total=None, branch_total=True, extra_expense_col=None):
    """A small Βιβλίο εσόδων/εξόδων like the SoftOne export (2 income rows, 2 expense rows, a branch)."""
    exp_group = [None, None, None, None, 'ΑΓΟΡΕΣ', 'ΔΑΠΑΝΕΣ', 'Λήψη Υπ', None]
    exp_head = ['Ημερ/νία', 'Παραστατικό', 'Αιτιολογία', 'Υποκ/μα', ' ΕΜΤ/ΤΩΝ 24%', ' Μ.Δ.Ε.Φ.', 'ηρεσίων', 'ΦΠΑ Εισροών']
    if extra_expense_col:
        exp_group.insert(7, None)
        exp_head.insert(7, extra_expense_col)
    rows = [
        ['Βιβλίο εσόδων/εξόδων 1/1/2025 - 31/12/2025'],
        ['ΚΑΤΣΙΡΟΥΜΠΑΣ ΑΘΑΝΑΣΙΟΣ, ΕΔΡΑ'],
        ['ΠΑΠΑΣΤΡΑΤΟΥ 36, ΠΕΙΡΑΙΑΣ, 18545'],
        ['Α.Φ.Μ. :052348493 ΔΟΥ :Ε ΠΕΙΡΑΙΑ'],
        ['Ημερομηνία εισαγωγής : 29/10/2026'],
        ['Έσοδα'],
        [None, None, None, None, 'ΠΩΛΗΣΙΕΣ', 'ΠΑΡΟΧΗ ΥΠΗΡΕΣΙΩΝ', None],
        ['Ημερ/νία', 'Παραστατικό', 'Αιτιολογία', 'Υποκ/μα', ' ΕΜΠ/ΤΩΝ 24%', ' ΧΟΝΔΡΙΚΗ 24%', 'ΦΠΑ Εκροών'],
        ['Από μεταφορά  ', None, None, None, 0, 0, 0],
        [D(2025, 2, 3), 'ΤΔΑ2', 'BLUE STAR FERRIES', 'ΕΔΡΑ', 560, None, 134.4],
        [D(2025, 3, 5), 'ΤΠΥ3', 'ZIA YACHTING', 'ΕΔΡΑ', 100, 200, 72],
        [D(2025, 3, 6), 'ΠΤΔ1', 'BLUE STAR FERRIES', 'ΕΔΡΑ', -60, None, -14.4],
        ['Σύνολα : ΕΔΡΑ  ', None, None, None, 600, 200, 192],
        ['Γενικά σύνολα', None, None, None, income_total or 900, 200, 216],
    ]
    if branch_total:
        rows.append(['Σύνολα περιόδου : ΥΠΟΚΑΤΑΣΤΗΜΑ', None, None, None, 300, 0, 24])
    rows += [
        [''],
        ['Έξοδα'],
        exp_group,
        exp_head,
        [D(2025, 2, 12), 'ΤΔΑ44054', 'ΙΣΧΥΣ ΑΕ', 'ΕΔΡΑ', 124, None, None] + ([None] if extra_expense_col else []) + [29.76],
        [D(2025, 4, 14), 'ΔΑΠΚ1', 'ΔΕΗ', 'ΕΔΡΑ', None, 50.5, 10] + ([None] if extra_expense_col else []) + [12.12],
        ['Γενικά σύνολα', None, None, None, 124, 50.5, 10] + ([0] if extra_expense_col else []) + [41.88],
    ]
    return rows


def xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class ParserTests(TestCase):
    def test_columns_map_to_categories(self):
        self.assertEqual(column_category(INCOME, 'ΠΩΛΗΣΙΕΣ', ' ΕΜΠ/ΤΩΝ 23%'), ('SALES', 23))
        self.assertEqual(column_category(INCOME, 'ΠΑΡΟΧΗ ΥΠΗΡΕΣΙΩΝ', ' ΛΙΑΝΙΚΉ 24%'), ('SERVICES', 24))
        self.assertEqual(column_category(INCOME, 'ΠΩΛΗΣΕΙΣ', ' ΛΙΑΝΙΚΗΣ 24%'), ('SALES_RETAIL', 24))
        self.assertEqual(column_category(INCOME, 'ΠΩΛΗΣΕΙΣ', 'ΕΕ 0%'), ('SALES_EU', 0))
        self.assertEqual(column_category(EXPENSE, 'ΑΓΟΡΕΣ', ' ΕΝΔΙΚΟΙΝΟΤΙΚΩΝ'), ('PURCHASES_EU', None))
        self.assertEqual(column_category(EXPENSE, 'Αγορ.Εμ', 'π.Ανευ ΕΛΓΑ'), ('PURCHASES', None))
        self.assertEqual(column_category(EXPENSE, 'ΑΓΟΡΕΣ', 'ΠΑΓΙΩΝ ΑΡΘ.39Α'), ('FIXED_ASSETS', None))
        self.assertEqual(column_category(EXPENSE, 'Λήψη Υπ', 'ηρεσίων'), ('SERVICES_RECEIVED', None))
        self.assertEqual(column_category(EXPENSE, 'ΔΑΠΑΝΕΣ', ' Χ.Δ.Ε.Φ.'), ('EXPENSES_NO_VAT', None))
        self.assertEqual(column_category(EXPENSE, '', 'ΕΙΣΦΟΡΕΣ ΕΦΚΑ'), ('EFKA', None))
        self.assertEqual(column_category(EXPENSE, '', 'ΦΠΑ Εισροών'), ('VAT', None))
        self.assertEqual(column_category(EXPENSE, '', 'ΚΑΤΙ ΑΛΛΟ'), (None, None))

    def test_reads_header_rows_and_totals(self):
        parsed = parse_book(book_rows())
        h = parsed['header']
        self.assertEqual((h['tax_id'], h['year'], h['owner_name']), ('052348493', 2025, 'ΚΑΤΣΙΡΟΥΜΠΑΣ ΑΘΑΝΑΣΙΟΣ'))
        income = [e for e in parsed['entries'] if e['kind'] == INCOME]
        self.assertEqual(len(income), 4)  # 3 rows + the branch year total
        zia = income[1]
        self.assertEqual([(l['category'], l['vat_rate'], l['net']) for l in zia['lines']],
                         [('SALES', 24, Decimal('100.00')), ('SERVICES', 24, Decimal('200.00'))])
        self.assertEqual(zia['vat'], Decimal('72.00'))
        self.assertEqual(income[2]['lines'][0]['net'], Decimal('-60.00'))  # credit note stays negative
        self.assertTrue(all(c['ok'] for c in parsed['checks']), parsed['checks'])

    def test_branch_total_becomes_one_year_end_entry(self):
        branch = [e for e in parse_book(book_rows())['entries'] if e.get('year_total')]
        self.assertEqual(len(branch), 1)
        self.assertEqual(branch[0]['date'], datetime.date(2025, 12, 31))
        self.assertEqual(branch[0]['lines'][0]['net'], Decimal('300.00'))

    def test_totals_mismatch_is_reported(self):
        failed = [c for c in parse_book(book_rows(income_total=950))['checks'] if not c['ok']]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]['expected'] - failed[0]['read'], Decimal('50.00'))

    def test_unknown_column_stops_the_file(self):
        with self.assertRaises(BookFileError):
            parse_book(book_rows(extra_expense_col='ΚΑΤΙ ΑΓΝΩΣΤΟ'))

    def test_not_a_book(self):
        with self.assertRaises(BookFileError):
            parse_book([['Λίστα πελατών'], ['A/A', 'Κωδικός']])


class ImporterTests(TestCase):
    def setUp(self):
        self.path = self._file(book_rows())

    def _file(self, rows):
        import tempfile, os
        fd, path = tempfile.mkstemp(suffix='.xlsx')
        with os.fdopen(fd, 'wb') as f:
            f.write(xlsx_bytes(rows))
        self.addCleanup(os.remove, path)
        return path

    def test_import_twice_adds_nothing_the_second_time(self):
        Customer.objects.create(name='BLUE STAR FERRIES')
        plan = plan_file(self.path, 'a.xlsx')
        self.assertEqual(plan['n_new'], 6)
        self.assertEqual(apply_plan(plan), 6)
        again = plan_file(self.path, 'a.xlsx')
        self.assertEqual((again['n_new'], again['n_existing']), (0, 6))
        self.assertEqual(Entry.objects.count(), 6)
        book = Book.objects.get()
        self.assertEqual((book.tax_id, book.short_name), ('052348493', 'Θανάσης'))
        self.assertEqual(Entry.objects.filter(customer__name='BLUE STAR FERRIES').count(), 2)
        zia = Entry.objects.get(document='ΤΠΥ3')
        self.assertEqual((zia.net_amount, zia.vat_amount, zia.lines.count()), (Decimal('300.00'), Decimal('72.00'), 2))

    def test_failed_check_is_not_imported(self):
        plan = plan_file(self._file(book_rows(income_total=950)), 'b.xlsx')
        with self.assertRaises(ValueError):
            apply_plan(plan)
        self.assertFalse(Entry.objects.exists())


class PageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('office', password='correct-horse-battery')
        self.client.force_login(self.user)
        self.upload = SimpleUploadedFile('Έσοδα_Έξοδα Θανάσης 2025.xlsx', xlsx_bytes(book_rows()))

    def _import(self):
        self.client.post(reverse('books:import'), {'step': 'upload', 'files': [self.upload]})
        return self.client.post(reverse('books:import'), {'step': 'confirm'})

    def test_upload_check_and_import(self):
        self.client.post(reverse('books:import'), {'step': 'upload', 'files': [self.upload]})
        page = self.client.get(reverse('books:import'))
        self.assertContains(page, '052348493')
        self.assertEqual(page.context['n_new'], 6)
        response = self.client.post(reverse('books:import'), {'step': 'confirm'})
        self.assertRedirects(response, reverse('books:overview'))
        self.assertEqual(Entry.objects.count(), 6)

    def test_overview_and_entries_pages(self):
        self._import()
        page = self.client.get(reverse('books:overview'), {'year': 2025})
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['totals']['income'], Decimal('1100.00'))   # 560+300−60+300 branch
        self.assertEqual(page.context['totals']['expenses'], Decimal('184.50'))
        self.assertEqual(page.context['months'][2]['income'], Decimal('240.00'))  # March: 300 − 60
        self.assertTrue(page.context['has_year_totals'])
        listing = self.client.get(reverse('books:entries'), {'year': 2025, 'kind': 'OUT'})
        self.assertEqual(listing.context['page'].paginator.count, 2)
        self.assertEqual(self.client.get(reverse('books:entries'), {'category': 'SERVICES'}).context['page'].paginator.count, 1)

    def test_excel_export(self):
        self._import()
        response = self.client.get(reverse('books:export'), {'year': 2025})
        self.assertEqual(response.status_code, 200)
        ws = openpyxl.load_workbook(io.BytesIO(response.content)).active
        self.assertEqual(ws.max_row, 7)  # header + 6 entries

    def test_add_edit_delete_entry(self):
        self._import()
        book = Book.objects.get()
        response = self.client.post(reverse('books:entry_new'), {
            'book': book.id, 'date': '2026-01-15', 'category': 'RENT', 'vat_rate': '', 'net': '250',
            'vat_amount': '0', 'document': 'ΑΠ1', 'counterparty': 'Ιδιοκτήτης'})
        self.assertEqual(response.status_code, 302)
        entry = Entry.objects.get(document='ΑΠ1')
        self.assertEqual((entry.kind, entry.net_amount, entry.source), (EXPENSE, Decimal('250.00'), 'MANUAL'))
        self.client.post(reverse('books:entry_edit', args=[entry.id]), {
            'book': book.id, 'date': '2026-01-15', 'category': 'SERVICES', 'vat_rate': '24', 'net': '100,50',
            'vat_amount': '24.12', 'document': 'ΤΠΥ9', 'counterparty': 'X', 'paid_on': '2026-02-01'})
        entry.refresh_from_db()
        self.assertEqual((entry.kind, entry.net_amount, entry.lines.get().vat_rate), (INCOME, Decimal('100.50'), 24))
        self.assertEqual(entry.paid_on, datetime.date(2026, 2, 1))
        self.client.post(reverse('books:entry_delete', args=[entry.id]))
        self.assertFalse(Entry.objects.filter(pk=entry.id).exists())

    def test_bad_form_input_is_refused(self):
        self._import()
        response = self.client.post(reverse('books:entry_new'), {'book': Book.objects.get().id, 'date': 'x', 'category': 'RENT', 'net': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Entry.objects.filter(source='MANUAL').count(), 0)

    def test_multi_line_import_keeps_its_amounts_when_edited(self):
        self._import()
        zia = Entry.objects.get(document='ΤΠΥ3')
        self.client.post(reverse('books:entry_edit', args=[zia.id]), {
            'book': zia.book_id, 'date': '2025-03-05', 'vat_amount': '72', 'document': 'ΤΠΥ3', 'counterparty': 'ZIA', 'mark': '400001234567890'})
        zia.refresh_from_db()
        self.assertEqual((zia.lines.count(), zia.net_amount, zia.mark), (2, Decimal('300.00'), '400001234567890'))

    def test_technicians_and_visitors_are_kept_out(self):
        tech = User.objects.create_user('tech', password='correct-horse-battery')
        set_role(tech, TECHNICIAN)
        self.client.force_login(tech)
        self.assertRedirects(self.client.get(reverse('books:overview')), reverse('app_hub'), fetch_redirect_response=False)
        self.client.logout()
        self.assertIn('/login/', self.client.get(reverse('books:export'))['Location'])


def party_list_rows(kind_title='Λίστα πελατών'):
    return [
        [kind_title], ['ΚΑΤΣΙΡΟΥΜΠΑΣ ΑΘΑΝΑΣΙΟΣ, ΕΔΡΑ'], ['ΠΑΠΑΣΤΡΑΤΟΥ 36'], ['Α.Φ.Μ. :052348493 ΔΟΥ :Ε ΠΕΙΡΑΙΑ'], [''],
        ['A/A', 'Κωδικός', 'Επωνυμία', 'Α.Φ.Μ.', 'Διεύθυνση', 'Περιοχή', 'Τ.Κ.', 'Τηλ.1', 'Τηλ.2', 'Fax', 'Web page', 'email'],
        [1, '30.00.0001', 'BLUE STAR FERRIES ΜΟΝΟΠΡΟΣΩΠΗ ΝΑΥΤΙΛΙΑΚΗ ΑΝΩΝΥΜΟΣ ΕΤΑΙΡΕΙΑ', '094385614', 'ΛΥΣΙΚΡΑΤΟΥΣ 1', 'ΑΘΗΝΑ',
         '17674', '2108919040', None, None, None, 'Office [e-iro@attica-group.com]'],
        [2, '30.00.0002', 'ZIA YACHTING', '', None, None, None, None, None, None, None, None],
    ]


class LinkingTests(TestCase):
    def test_names_compare_without_form_accents_or_dates(self):
        from .linking import clean_name, name_key
        self.assertEqual(name_key('Ισχύς Α.Ε.'), name_key('ΙΣΧΥΣ AE'))          # Latin AE, accents, dots
        self.assertEqual(name_key('BLUE STAR FERRIES N.A.E'), name_key('BLUE STAR FERRIES ΜΟΝΟΠΡΟΣΩΠΗ NAE'))
        self.assertEqual(clean_name('COSMOTE (04/01/21-03/02/21)'), 'COSMOTE')
        self.assertEqual(clean_name('COSMOTE 06/02/21-05/03/21'), 'COSMOTE')
        self.assertEqual(clean_name('BLUE STAR FERRIES - DIAGORAS'), 'BLUE STAR FERRIES')
        self.assertEqual(clean_name('ΕΝΟΙΚΙΟ 01/2020'), 'ΕΝΟΙΚΙΟ')

    def _entry(self, kind, name, book=None):
        book = book or Book.objects.get_or_create(tax_id='052348493', defaults={'owner_name': 'Χ', 'short_name': 'Θ'})[0]
        return Entry.objects.create(book=book, kind=kind, date=datetime.date(2025, 1, 1), counterparty=name,
                                    net_amount=Decimal('10'))

    def test_every_line_gets_a_card_once(self):
        from .linking import link_entries
        from tracker.models import Supplier
        isxys = Supplier.objects.create(name='ΙΣΧΥΣ ΑΕ ΕΜΠΟΡΙΚΗ ΕΙΣΑΓΩΓΙΚΗ')
        a = self._entry(EXPENSE, 'ΙΣΧΥΣ ΑΕ')                     # starts the longer name -> same card
        b = self._entry(EXPENSE, 'COSMOTE 06/02/21-05/03/21')
        c = self._entry(EXPENSE, 'COSMOTE (04/01/21-03/02/21)')   # same new card as b
        d = self._entry(EXPENSE, 'ΕΝΟΙΚΙΟ 01/2020')               # a description, not a company
        e = self._entry(INCOME, 'BLUE STAR FERRIES - DIAGORAS')
        self.assertEqual(link_entries(), (4, 2))
        for x in (a, b, c, d, e):
            x.refresh_from_db()
        self.assertEqual(a.supplier, isxys)
        self.assertEqual((b.supplier.name, c.supplier_id), ('COSMOTE', b.supplier_id))
        self.assertIsNone(d.supplier)
        self.assertEqual(e.customer.name, 'BLUE STAR FERRIES')
        self.assertEqual(link_entries(), (0, 0))

    def test_two_possible_cards_means_no_guess(self):
        from .linking import link_entries
        from tracker.models import Supplier
        Supplier.objects.create(name='ΠΑΡΠΑΝΕΛΑΣ ΗΛΕΚΤΡΟΝΙΚΑ')
        Supplier.objects.create(name='ΠΑΡΠΑΝΕΛΑΣ ΗΛΕΚΤΡΟΛΟΓΙΚΑ')
        entry = self._entry(EXPENSE, 'ΠΑΡΠΑΝΕΛΑΣ')
        link_entries()
        entry.refresh_from_db()
        self.assertEqual(entry.supplier.name, 'ΠΑΡΠΑΝΕΛΑΣ')        # its own card, joined by hand if needed

    def test_client_list_fills_cards_and_matches_by_tax_id(self):
        from .linking import apply_party_list, link_entries, parse_party_list, plan_party_list
        Customer.objects.create(name='BLUE STAR FERRIES NAE')        # already in the tracker
        parsed = parse_party_list(party_list_rows())
        self.assertEqual((parsed['kind'], len(parsed['rows'])), (INCOME, 2))
        plan = plan_party_list(INCOME, parsed['rows'] + parsed['rows'])   # same list twice: no duplicates
        self.assertEqual((len(plan['new']), len(plan['update'])), (1, 1))
        self.assertEqual(apply_party_list(plan), (1, 1))
        blue = Customer.objects.get(name='BLUE STAR FERRIES NAE')
        self.assertEqual((blue.tax_id, blue.email, blue.city), ('094385614', 'e-iro@attica-group.com', 'ΑΘΗΝΑ 17674'))
        # the list's full name is remembered, so a book line with it finds the same card
        entry = self._entry(INCOME, 'BLUE STAR FERRIES ΜΟΝΟΠΡΟΣΩΠΗ ΝΑΥΤΙΛΙΑΚΗ ΑΝΩΝΥΜΟΣ ΕΤΑΙΡΕΙΑ')
        link_entries()
        entry.refresh_from_db()
        self.assertEqual(entry.customer, blue)
        again = plan_party_list(INCOME, parsed['rows'])
        self.assertEqual((len(again['new']), len(again['update'])), (0, 2))
        self.assertIsNone(parse_party_list(book_rows()))

    def test_same_name_other_tax_id_is_another_company(self):
        from .linking import parse_party_list, plan_party_list
        Customer.objects.create(name='BLUE STAR FERRIES ΜΟΝΟΠΡΟΣΩΠΗ ΝΑΥΤΙΛΙΑΚΗ ΑΝΩΝΥΜΟΣ ΕΤΑΙΡΕΙΑ', tax_id='999999999')
        plan = plan_party_list(INCOME, parse_party_list(party_list_rows())['rows'][:1])
        self.assertEqual(len(plan['new']), 1)

    def test_merge_moves_everything_and_remembers_the_name(self):
        from finance.models import Invoice
        from .linking import link_entries, merge, similar_parties
        keep = Customer.objects.create(name='ZIA YACHTING SA', tax_id='123456789')
        dupe = Customer.objects.create(name='ZIA YACHTING CHARTERS', phone='210 1234567')
        self._entry(INCOME, 'ZIA YACHTING CHARTERS')
        link_entries()
        Invoice.objects.create(invoice_number='1', customer=dupe, total_amount=50, status='UNPAID')
        self.assertIn(dupe, similar_parties(keep))
        merge(dupe, keep)
        self.assertFalse(Customer.objects.filter(pk=dupe.pk).exists())
        keep.refresh_from_db()
        self.assertEqual((keep.book_entries.count(), Invoice.objects.get().customer, keep.phone), (1, keep, '210 1234567'))
        later = self._entry(INCOME, 'ZIA YACHTING CHARTERS')
        link_entries()
        later.refresh_from_db()
        self.assertEqual(later.customer, keep)


class CardPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(User.objects.create_user('office', password='correct-horse-battery'))
        self.client.post(reverse('books:import'), {'step': 'upload', 'files': [
            SimpleUploadedFile('Έσοδα_Έξοδα Θανάσης 2025.xlsx', xlsx_bytes(book_rows())),
            SimpleUploadedFile('Θανάσης Πελάτες.xlsx', xlsx_bytes(party_list_rows()))]})

    def test_import_page_shows_lists_and_imports_them_first(self):
        page = self.client.get(reverse('books:import'))
        self.assertEqual([(l['kind'], l['n_new']) for l in page.context['lists']], [(INCOME, 2)])
        self.client.post(reverse('books:import'), {'step': 'confirm'})
        blue = Customer.objects.get(tax_id='094385614')
        self.assertEqual(blue.book_entries.count(), 2)                # BLUE STAR FERRIES lines found the list's card
        self.assertEqual(Customer.objects.get(name='ZIA YACHTING').book_entries.count(), 1)

    def test_book_switch_replaces_the_book(self):
        self.client.post(reverse('books:import'), {'step': 'confirm'})
        first = Book.objects.first()
        other = Book.objects.create(short_name='Σπύρος', tax_id='000000002')
        blue = Customer.objects.get(tax_id='094385614')
        for url in (reverse('books:parties', args=['clients']), reverse('books:party', args=['clients', blue.id])):
            page = self.client.get(url, {'book': other.id, 'year': 2025})
            self.assertContains(page, f'href="?book={first.id}&year=2025"')   # not ?book=1&…&book=2
            self.assertContains(page, 'href="?year=2025"')                    # both books
        # a search with & in it survives in the links, and paging / cards keep the chosen book
        page = self.client.get(reverse('books:parties', args=['clients']), {'book': first.id, 'q': 'A&B'})
        self.assertEqual(page.context['keep'], 'q=A%26B')
        self.assertEqual(page.context['keep_book'], f'book={first.id}&q=A%26B')

    def test_lists_cards_and_printable_card(self):
        self.client.post(reverse('books:import'), {'step': 'confirm'})
        blue = Customer.objects.get(tax_id='094385614')
        listing = self.client.get(reverse('books:parties', args=['clients']), {'year': 2025})
        self.assertContains(listing, blue.name)
        self.assertEqual(listing.context['totals']['net'], Decimal('800.00'))   # 560 − 60 + 300 (branch has no card)
        card = self.client.get(reverse('books:party', args=['clients', blue.id]))
        self.assertEqual(card.status_code, 200)
        self.assertEqual(card.context['sums']['net'], Decimal('500.00'))
        self.assertEqual([e.running for e in card.context['entries']], [Decimal('694.40'), Decimal('620.00')])
        self.assertContains(card, 'window.print()')
        export = self.client.get(reverse('books:party', args=['clients', blue.id]), {'export': 'xlsx'})
        self.assertIn("filename*=UTF-8''", export['Content-Disposition'])
        self.assertEqual(openpyxl.load_workbook(io.BytesIO(export.content)).active.max_row, 6)
        suppliers = self.client.get(reverse('books:parties', args=['suppliers']))
        self.assertEqual(suppliers.status_code, 200)
        self.assertEqual(self.client.get('/books/others/').status_code, 404)

    def test_join_two_cards_from_the_card(self):
        self.client.post(reverse('books:import'), {'step': 'confirm'})
        blue, zia = Customer.objects.get(tax_id='094385614'), Customer.objects.get(name='ZIA YACHTING')
        self.client.post(reverse('books:party', args=['clients', blue.id]), {'merge_from': zia.id})
        self.assertFalse(Customer.objects.filter(pk=zia.pk).exists())
        self.assertEqual(blue.book_entries.count(), 3)

    def test_technicians_cannot_open_cards(self):
        tech = User.objects.create_user('tech', password='correct-horse-battery')
        set_role(tech, TECHNICIAN)
        self.client.force_login(tech)
        self.assertEqual(self.client.get(reverse('books:parties', args=['clients'])).status_code, 302)


class ImportInRoundsTests(TestCase):
    """The live server stops long requests, so checking and importing go a file at a time when slow."""

    def test_check_and_import_continue_round_after_round(self):
        from unittest import mock
        cache.clear()
        self.client.force_login(User.objects.create_user('office', password='correct-horse-battery'))
        rows_2024 = book_rows()
        rows_2024[0] = ['Βιβλίο εσόδων/εξόδων 1/1/2024 - 31/12/2024']
        for r in rows_2024:
            if r and isinstance(r[0], datetime.datetime):
                r[0] = r[0].replace(year=2024)
        files = [SimpleUploadedFile('Έσοδα_Έξοδα 2025.xlsx', xlsx_bytes(book_rows())),
                 SimpleUploadedFile('Έσοδα_Έξοδα 2024.xlsx', xlsx_bytes(rows_2024)),
                 SimpleUploadedFile('Θανάσης Πελάτες.xlsx', xlsx_bytes(party_list_rows()))]
        with mock.patch('books.views.ROUND_SECONDS', -1):        # every round does one file
            self.client.post(reverse('books:import'), {'step': 'upload', 'files': files})
            first = self.client.get(reverse('books:import'))
            self.assertTemplateUsed(first, 'books/import_working.html')
            self.assertEqual((first.context['done'], first.context['total']), (1, 3))
            self.client.get(reverse('books:import'))
            page = self.client.get(reverse('books:import'))
            self.assertTemplateUsed(page, 'books/import.html')
            self.assertEqual((page.context['n_new'], len(page.context['lists'])), (12, 1))
            rounds = 0
            response = self.client.post(reverse('books:import'), {'step': 'confirm'})
            while response.status_code == 200:
                rounds += 1
                response = self.client.post(reverse('books:import'), {'step': 'confirm'})
        self.assertGreater(rounds, 2)        # 2 more files, then linking card by card
        self.assertEqual(Entry.objects.count(), 12)
        self.assertEqual(Customer.objects.get(tax_id='094385614').book_entries.count(), 4)
        self.assertEqual(Book.objects.get().short_name, 'Θανάσης')
