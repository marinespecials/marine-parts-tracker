"""myDATA import and the price history from invoice lines. The XML here is made up: no real invoices."""
import datetime
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from tracker.models import Supplier
from tracker.roles import ADMIN, set_role

from . import mydata, mydata_import
from .models import EXPENSE, INCOME, Book, Entry, EntryLine, MyDataDoc, MyDataLine, MyDataSync

US, SUPPLIER_VAT, CLIENT_VAT = '111111111', '222222222', '333333333'
ACCOUNTS = {'TEST': ('user', 'key')}


def line(n, descr, qty, net, vat_cat='1', vat='', code='', cls=''):
    vat = vat or str((Decimal(net) * Decimal('0.24')).quantize(Decimal('0.01')))
    return f"""<invoiceDetails><lineNumber>{n}</lineNumber><itemCode>{code}</itemCode><itemDescr>{descr}</itemDescr>
        <quantity>{qty}</quantity><netValue>{net}</netValue><vatCategory>{vat_cat}</vatCategory><vatAmount>{vat}</vatAmount>{cls}</invoiceDetails>"""


def invoice(mark, issuer, counterpart, day, lines, kind='1.1', name='ΠΡΟΜΗΘΕΥΤΗΣ ΑΕ', aa='10'):
    net = sum(Decimal(x.split('<netValue>')[1].split('<')[0]) for x in lines)
    vat = sum(Decimal(x.split('<vatAmount>')[1].split('<')[0]) for x in lines)
    return f"""<invoice><uid>x</uid><mark>{mark}</mark>
        <issuer><vatNumber>{issuer}</vatNumber><country>GR</country><branch>0</branch><name>{name}</name></issuer>
        <counterpart><vatNumber>{counterpart}</vatNumber><country>GR</country><branch>0</branch></counterpart>
        <invoiceHeader><series>ΤΔΑ</series><aa>{aa}</aa><issueDate>{day}</issueDate><invoiceType>{kind}</invoiceType><currency>EUR</currency></invoiceHeader>
        {''.join(lines)}
        <invoiceSummary><totalNetValue>{net}</totalNetValue><totalVatAmount>{vat}</totalVatAmount><totalGrossValue>{net + vat}</totalGrossValue></invoiceSummary>
        <downloadingInvoiceUrl>https://example.com/{mark}</downloadingInvoiceUrl></invoice>"""


def page(*invoices, cont=None, cancelled=()):
    token = (f'<continuationToken><nextPartitionKey>{cont[0]}</nextPartitionKey><nextRowKey>{cont[1]}</nextRowKey>'
             f'</continuationToken>' if cont else '')
    canc = ''.join(f'<cancelledInvoice><invoiceMark>{m}</invoiceMark><cancellationMark>9{m}</cancellationMark>'
                   f'</cancelledInvoice>' for m in cancelled)
    return (f'<?xml version="1.0" encoding="utf-8"?><RequestedDoc xmlns="http://www.aade.gr/myDATA/invoice/v1.0">'
            f'{token}<invoicesDoc>{"".join(invoices)}</invoicesDoc>'
            f'<cancelledInvoicesDoc>{canc}</cancelledInvoicesDoc></RequestedDoc>').encode('utf-8')


@override_settings(MYDATA_ACCOUNTS=ACCOUNTS)
class MyDataImportTests(TestCase):
    def setUp(self):
        self.book = Book.objects.create(short_name='Test', tax_id=US)
        # the Excel books reach until 31/10/2026
        self.supplier = Supplier.objects.create(name='ΠΡΟΜΗΘΕΥΤΗΣ ΑΕ', tax_id=SUPPLIER_VAT)
        self.old = Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2026, 10, 5),
                                        counterparty='ΠΡΟΜΗΘΕΥΤΗΣ', supplier=self.supplier, net_amount=Decimal('100'),
                                        vat_amount=Decimal('24'), source='IMPORT', import_key='x1')
        Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2026, 10, 31), counterparty='ΑΛΛΟΣ',
                             net_amount=Decimal('1'), vat_amount=Decimal('0'), source='IMPORT', import_key='x2')

    def run_with(self, pages_by_direction, start=datetime.date(2026, 10, 1)):
        calls = []

        def fake(codes, direction, first, last, cont=None):
            calls.append((direction, cont))
            pages = pages_by_direction.get(direction, [page()])
            return pages[len([c for c in calls if c[0] == direction]) - 1]

        state = {'tasks': mydata_import.plan_tasks(start, today=datetime.date(2026, 12, 20)), 'cont': None,
                 'counts': {}, 'errors': []}
        with mock.patch.object(mydata, 'fetch_page', side_effect=fake):
            while not mydata_import.run_round(state):
                self.assertFalse(state['wait'])
        return state, calls

    def test_parse_reads_lines_totals_and_paging(self):
        body = page(invoice('400001', SUPPLIER_VAT, US, '2026-11-03',
                            [line(1, 'BATTERY 12V 5AH', '12', '102', code='B5'), line(2, 'ΕΙΣΦΟΡΑ', '1', '2.40')]),
                    cont=('p1', 'r1'), cancelled=['400009'])
        docs, cancelled, cont = mydata.parse(body)
        self.assertEqual(cont, ('p1', 'r1'))
        self.assertEqual(cancelled, ['400009'])
        doc = docs[0]
        self.assertEqual((doc['mark'], doc['type'], doc['date']), ('400001', '1.1', datetime.date(2026, 11, 3)))
        self.assertEqual(doc['net'], Decimal('104.40'))
        self.assertEqual(doc['lines'][0]['description'], 'BATTERY 12V 5AH')
        self.assertEqual(doc['lines'][0]['quantity'], Decimal('12'))
        self.assertEqual(doc['pdf_url'], 'https://example.com/400001')

    def test_links_old_documents_adds_new_ones_and_never_twice(self):
        purchases = [page(
            # in the Excel book already, two days later there: gets the ΜΑΡΚ, no new entry
            invoice('400001', SUPPLIER_VAT, US, '2026-10-03', [line(1, 'BATTERY 12V 5AH', '10', '100')]),
            # in the Excel period but not in the book: left to check
            invoice('400002', SUPPLIER_VAT, US, '2026-10-20', [line(1, 'BATTERY 12V 5AH', '1', '9')]),
            # after the Excel books: a new entry, with a new card for a new supplier
            invoice('400003', '444444444', US, '2026-11-10', [line(1, 'CABLE 4MM', '30', '28.48')], name='ΚΑΛΩΔΙΑ ΕΕ'),
            # a delivery note: no money for the book
            invoice('400004', SUPPLIER_VAT, US, '2026-11-11', [line(1, 'BATTERY 12V 5AH', '2', '0')], kind='9.3'),
        )]
        sales = [page(invoice('400010', US, CLIENT_VAT, '2026-11-12',
                              [line(1, 'BATTERY 12V 5AH', '2', '30', cls='<incomeClassification><icls:classificationType xmlns:icls="x">E3_561_001</icls:classificationType><icls:classificationCategory xmlns:icls="x">category1_1</icls:classificationCategory></incomeClassification>')],
                              name='ΕΜΕΙΣ'))]
        state, _calls = self.run_with({'PURCHASES': purchases, 'SALES': sales})
        self.assertEqual(state['counts'].get('LINKED'), 1)
        self.assertEqual(state['counts'].get('OUTSIDE'), 1)
        self.assertEqual(state['counts'].get('CREATED'), 2)
        self.assertEqual(state['counts'].get('SKIPPED'), 1)

        self.old.refresh_from_db()
        self.assertEqual(self.old.mark, '400001')
        self.assertEqual(self.old.drive_url, 'https://example.com/400001')
        new = Entry.objects.get(mark='400003')
        self.assertEqual((new.kind, new.source, new.net_amount, new.vat_amount), (EXPENSE, 'MYDATA', Decimal('28.48'), Decimal('6.84')))
        self.assertEqual(new.supplier.tax_id, '444444444')
        self.assertEqual(list(new.lines.values_list('category', 'vat_rate', 'net')), [('PURCHASES', 24, Decimal('28.48'))])
        sale = Entry.objects.get(mark='400010')
        self.assertEqual((sale.kind, sale.customer.tax_id), (INCOME, CLIENT_VAT))
        self.assertEqual(sale.lines.get().category, 'SALES')
        self.assertEqual(MyDataSync.objects.get(book=self.book, direction='PURCHASES').fetched_until, datetime.date(2026, 12, 20))

        # fetching the same documents again changes nothing
        n_entries, n_lines = Entry.objects.count(), EntryLine.objects.count()
        self.run_with({'PURCHASES': purchases, 'SALES': sales})
        self.assertEqual((Entry.objects.count(), EntryLine.objects.count()), (n_entries, n_lines))
        self.assertEqual(MyDataLine.objects.count(), 5)

    def test_pages_are_followed_and_cancelled_documents_removed(self):
        first = page(invoice('400021', SUPPLIER_VAT, US, '2026-11-20', [line(1, 'A', '1', '50')]), cont=('p', 'r'))
        second = page(invoice('400022', SUPPLIER_VAT, US, '2026-11-21', [line(1, 'B', '1', '60')], aa='11'),
                      cancelled=['400021'])
        _state, calls = self.run_with({'PURCHASES': [first, second]})
        self.assertIn(('PURCHASES', ('p', 'r')), calls)
        self.assertFalse(Entry.objects.filter(mark='400021').exists())
        self.assertTrue(Entry.objects.filter(mark='400022').exists())
        self.assertEqual(MyDataDoc.objects.get(mark='400021').status, MyDataDoc.CANCELLED)

    def test_rate_limit_waits_and_continues(self):
        body = page(invoice('400031', SUPPLIER_VAT, US, '2026-11-20', [line(1, 'A', '1', '50')]))
        answers = [mydata.RateLimited(61), body, page(), page()]

        def fake(*args, **kwargs):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a

        state = {'tasks': mydata_import.plan_tasks(datetime.date(2026, 11, 1), today=datetime.date(2026, 12, 20)),
                 'cont': None, 'counts': {}, 'errors': []}
        with mock.patch.object(mydata, 'fetch_page', side_effect=fake):
            self.assertFalse(mydata_import.run_round(state))
            self.assertEqual(state['wait'], 61)
            self.assertEqual(len(state['tasks']), 2)
            self.assertTrue(mydata_import.run_round(state))
        self.assertTrue(Entry.objects.filter(mark='400031').exists())

    def test_refused_codes_are_reported_not_fatal(self):
        def fake(*args, **kwargs):
            raise mydata.MyDataError('myDATA refused the API codes (check the user name and the key).')
        state = {'tasks': mydata_import.plan_tasks(None, today=datetime.date(2026, 12, 20)), 'cont': None,
                 'counts': {}, 'errors': []}
        with mock.patch.object(mydata, 'fetch_page', side_effect=fake):
            self.assertTrue(mydata_import.run_round(state))
        self.assertEqual(len(state['errors']), 2)
        self.assertIn('refused', MyDataSync.objects.get(book=self.book, direction='SALES').last_error)

    def test_documents_to_check_can_be_added_or_hidden(self):
        self.run_with({'PURCHASES': [page(
            invoice('400041', SUPPLIER_VAT, US, '2026-10-20', [line(1, 'A', '1', '9')]),
            invoice('400042', SUPPLIER_VAT, US, '2026-10-21', [line(1, 'B', '1', '7')], aa='11'))]})
        groups = mydata_import.outside_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['docs']), 2)
        user = User.objects.create_user('admin-test', password='x-' * 8)
        set_role(user, ADMIN)
        self.client.force_login(user)
        a, b = MyDataDoc.objects.get(mark='400041'), MyDataDoc.objects.get(mark='400042')
        self.client.post(reverse('books:mydata_check'), {'ids': [a.id], 'action': 'add'})
        self.client.post(reverse('books:mydata_check'), {'ids': [b.id], 'action': 'hide'})
        self.assertEqual(Entry.objects.get(mark='400041').supplier, self.supplier)
        self.assertFalse(Entry.objects.filter(mark='400042').exists())
        self.assertEqual(MyDataDoc.objects.get(mark='400042').status, MyDataDoc.SKIPPED)
        page_html = self.client.get(reverse('books:mydata')).content.decode()
        self.assertNotIn('400042', page_html)

    def test_price_history_pages(self):
        self.run_with({'PURCHASES': [page(
            invoice('400051', SUPPLIER_VAT, US, '2026-11-02', [line(1, 'Battery 12V 5Ah', '10', '100', code='B5')]),
            invoice('400052', SUPPLIER_VAT, US, '2026-12-02', [line(1, 'BATTERY 12V 5AH', '10', '120', code='B5')], aa='11'),
        )], 'SALES': [page(invoice('400053', US, CLIENT_VAT, '2026-12-05', [line(1, 'BATTERY 12V 5AH', '1', '20')]))]})
        user = User.objects.create_user('admin-test', password='x-' * 8)
        set_role(user, ADMIN)
        self.client.force_login(user)
        r = self.client.get(reverse('books:prices'), {'q': 'battery 5ah'})
        self.assertEqual(r.status_code, 200)
        items = r.context['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['buy']['price'], Decimal('12.00'))
        self.assertEqual(items[0]['buy']['change'], Decimal('20.0'))
        self.assertEqual(items[0]['sell']['price'], Decimal('20.00'))
        r = self.client.get(reverse('books:prices'), {'item': items[0]['key']})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['stats']['margin'], Decimal('66.7'))
        self.assertEqual(len(r.context['rows']), 3)
        # the supplier's card lists what was bought from them
        r = self.client.get(reverse('books:party', args=['suppliers', self.supplier.id]))
        self.assertEqual([i['name'] for i in r.context['item_prices']], ['BATTERY 12V 5AH'])

    def test_names_escaped_twice_and_fees_are_cleaned(self):
        self.run_with({'PURCHASES': [page(invoice('400061', '555555555', US, '2026-11-02', [
            line(1, 'SOLAR PANEL 100W', '1', '100'), line(2, 'ΕΙΣΦΟΡΑ ΑΝΑΚΥΚΛΩΣΗΣ', '1', '2'),
            line(3, 'ΠΛΑΣΤΙΚΗ ΣΑΚΟΥΛΑ', '1', '0.03')], name='SAIL &amp;amp; SOLAR BV'))]})
        self.assertEqual(MyDataDoc.objects.get(mark='400061').other_name, 'SAIL & SOLAR BV')
        self.assertTrue(Supplier.objects.filter(name='SAIL & SOLAR BV').exists())
        from .price_views import items_summary, priced_lines
        self.assertEqual([i['name'] for i in items_summary(priced_lines())], ['SOLAR PANEL 100W'])

    def test_codes_come_from_the_book_name(self):
        self.assertEqual(mydata.account_name(Book(short_name='Θανάσης')), 'THANASIS')
        self.assertEqual(mydata.account_name(Book(short_name='Σπύρος')), 'SPYROS')
        self.assertEqual(mydata.codes_for(self.book), ('user', 'key'))
