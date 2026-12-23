import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from books.linking import link_entries
from books.models import EXPENSE, INCOME, Book, Entry
from finance.models import Invoice
from tracker.models import Customer, PurchaseOrder, Supplier
from tracker.roles import OFFICE, set_role


class RemovePartiesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('thanasis', password='x')
        set_role(self.user, OFFICE)
        self.client.force_login(self.user)
        self.book = Book.objects.create(tax_id='111111111', owner_name='ΘΑΝΑΣΗΣ', short_name='Θανάσης')
        self.old = Supplier.objects.create(name='OLD SUPPLIER')
        Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2015, 3, 1), counterparty='OLD SUPPLIER',
                             supplier=self.old, net_amount=Decimal('100'))
        self.unused = Supplier.objects.create(name='NEVER USED')

    def test_card_without_history_is_deleted_with_history_is_hidden(self):
        url = reverse('books:parties', args=['suppliers'])
        self.client.post(url, {'ids': [self.old.id, self.unused.id], 'action': 'remove'})
        self.assertFalse(Supplier.objects.filter(pk=self.unused.pk).exists())
        self.old.refresh_from_db()
        self.assertTrue(self.old.archived)
        # the books keep the entry and its link
        self.assertEqual(Entry.objects.get().supplier, self.old)
        # gone from the lists and pickers
        self.assertNotContains(self.client.get(url), 'OLD SUPPLIER')
        self.assertNotContains(self.client.get(reverse('books:entry_new')), 'OLD SUPPLIER')
        # but listed under "hidden", and can come back
        self.assertContains(self.client.get(url + '?hidden=1'), 'OLD SUPPLIER')
        self.client.post(url + '?hidden=1', {'ids': [self.old.id], 'action': 'restore'})
        self.old.refresh_from_db()
        self.assertFalse(self.old.archived)

    def test_removing_a_client_never_deletes_its_invoices(self):
        c = Customer.objects.create(name='OLD CLIENT')
        Invoice.objects.create(invoice_number='1', customer=c, total_amount=Decimal('50'), status='PAID')
        self.client.post(reverse('books:party', args=['clients', c.id]), {'action': 'remove'})
        c.refresh_from_db()
        self.assertTrue(c.archived)
        self.assertEqual(Invoice.objects.count(), 1)

    def test_filter_finds_cards_with_nothing_since_a_year(self):
        recent = Supplier.objects.create(name='RECENT SUPPLIER')
        Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2026, 5, 1), counterparty='RECENT SUPPLIER',
                             supplier=recent, net_amount=Decimal('10'))
        r = self.client.get(reverse('books:parties', args=['suppliers']) + '?before=2020')
        self.assertContains(r, 'OLD SUPPLIER')
        self.assertNotContains(r, 'RECENT SUPPLIER')

    def test_a_new_document_brings_a_hidden_card_back(self):
        self.old.archived = True
        self.old.save()
        Entry.objects.create(book=self.book, kind=EXPENSE, date=timezone.localdate(), counterparty='OLD SUPPLIER',
                             net_amount=Decimal('20'))
        link_entries()
        self.old.refresh_from_db()
        self.assertFalse(self.old.archived)
        self.assertEqual(Supplier.objects.filter(name='OLD SUPPLIER').count(), 1)  # no duplicate card

    def test_card_page_offers_delete_or_hide(self):
        r = self.client.get(reverse('books:party', args=['suppliers', self.unused.id]))
        self.assertContains(r, 'name="action" value="remove"')
        self.assertEqual(r.context['usage'], {})
        self.assertEqual(self.client.get(reverse('books:party', args=['suppliers', self.old.id])).context['usage'],
                         {'book_entries': 1})
        r = self.client.post(reverse('books:party', args=['suppliers', self.unused.id]), {'action': 'remove'})
        self.assertRedirects(r, reverse('books:parties', args=['suppliers']))
        self.assertFalse(Supplier.objects.filter(pk=self.unused.pk).exists())


class OneCardPerPartyTests(TestCase):
    """The client and supplier pages were joined with the book cards: one list, one card."""

    def setUp(self):
        self.user = User.objects.create_user('boss', password='correct-horse-battery', is_superuser=True)
        self.client.force_login(self.user)
        self.book = Book.objects.create(tax_id='111111111', owner_name='ΘΑΝΑΣΗΣ', short_name='Θανάσης')
        self.c = Customer.objects.create(name='M/V BLUE')
        for n, amount in ((1, '100'), (2, '50')):
            Entry.objects.create(book=self.book, kind='IN', date=datetime.date(2018, n, 1), counterparty='M/V BLUE',
                                 customer=self.c, net_amount=Decimal(amount))
        today = timezone.localdate()
        Invoice.objects.create(invoice_number='INV-7', customer=self.c, total_amount=Decimal('70'), status='UNPAID', issue_date=today)
        Invoice.objects.create(invoice_number='INV-8', customer=self.c, total_amount=Decimal('30'), status='PAID', issue_date=today)
        Invoice.objects.create(invoice_number='ORD-9', customer=self.c, total_amount=Decimal('20'), status='PENDING', issue_date=today)
        self.s = Supplier.objects.create(name='JABSCO')
        PurchaseOrder.objects.create(po_number='PO-5', supplier=self.s, total_amount=Decimal('40'))
        self.clients = reverse('books:parties', args=['clients'])
        self.card = reverse('books:party', args=['clients', self.c.id])

    def test_list_counts_orders_without_multiplying_the_book_sums(self):
        row = self.client.get(self.clients).context['page'].object_list[0]
        self.assertEqual((row.n, row.net, row.n_docs, row.amount), (2, Decimal('150'), 3, Decimal('70')))
        self.assertEqual(row.last_seen, timezone.localdate())
        row = self.client.get(reverse('books:parties', args=['suppliers'])).context['page'].object_list[0]
        self.assertEqual((row.name, row.n, row.n_docs, row.amount), ('JABSCO', 0, 1, Decimal('40')))

    def test_a_client_with_recent_orders_is_not_offered_as_old(self):
        self.assertNotContains(self.client.get(self.clients, {'before': 2020}), 'M/V BLUE')

    def test_cards_with_no_activity_are_counted_and_found_by_search(self):
        Customer.objects.create(name='NEW YACHT')
        r = self.client.get(self.clients)
        self.assertNotContains(r, 'NEW YACHT')
        self.assertEqual(r.context['n_idle'], 1)
        self.assertContains(self.client.get(self.clients, {'all': 1}), 'NEW YACHT')
        self.assertContains(self.client.get(self.clients, {'q': 'new y'}), 'NEW YACHT')

    def test_card_shows_books_and_orders_and_saves_details(self):
        r = self.client.get(self.card)
        for text in ('INV-7', 'INV-8', 'ORD-9', '01/02/2018', 'name="negotiation_notes"', 'name="tax_office"'):
            self.assertContains(r, text)
        save = reverse('finance:client_ledger', args=[self.c.id])
        r = self.client.post(save, {'update_details': '1', 'name': 'M/V BLUE II', 'phone': '210'})
        self.assertRedirects(r, self.card + '#sec-details', fetch_redirect_response=False)
        self.client.post(save, {'update_profile': '1', 'internal_rating': 'C', 'payment_terms_days': '60', 'negotiation_notes': 'Μετρητά'})
        r = self.client.get(self.card)
        self.assertContains(r, 'M/V BLUE II')
        self.assertContains(r, 'Μετρητά')
        self.assertEqual((r.context['profile'].internal_rating, r.context['profile'].payment_terms_days), ('C', 60))

    def test_supplier_card_and_form(self):
        card = reverse('books:party', args=['suppliers', self.s.id])
        self.assertContains(self.client.get(card), 'PO-5')
        self.client.post(reverse('supplier_detail', args=[self.s.id]), {'name': 'JABSCO', 'contact_person': 'Νίκος'})
        self.assertContains(self.client.get(card), 'Νίκος')
        r = self.client.post(reverse('supplier_list'), {'name': 'VOLVO'})
        self.assertRedirects(r, reverse('books:party', args=['suppliers', Supplier.objects.get(name='VOLVO').id]))

    def test_old_addresses_lead_to_the_new_pages(self):
        self.assertRedirects(self.client.get(reverse('client_list') + '?q=blue'), self.clients + '?q=blue')
        self.assertRedirects(self.client.get(reverse('supplier_list')), reverse('books:parties', args=['suppliers']))
        self.assertRedirects(self.client.get(reverse('finance:client_ledger', args=[self.c.id])), self.card)
        self.assertRedirects(self.client.get(reverse('supplier_detail', args=[self.s.id])),
                             reverse('books:party', args=['suppliers', self.s.id]))

    def test_short_menu_keeps_the_moved_pages_one_click_away(self):
        page = self.client.get(reverse('activity')).content.decode()
        menu = page[page.index('<nav class="nav">'):page.index('</aside>')]
        self.assertEqual(menu.count('<a '), 15)
        for name, start in (('active_board', 'orders_dashboard'), ('stock_count', 'inventory_list'), ('print_labels', 'inventory_list'),
                            ('finance:bulk_import', 'finance:dashboard'), ('finance:export_finances', 'finance:dashboard'),
                            ('books:prices', 'books:overview')):
            link = f'href="{reverse(name)}"'
            self.assertNotIn(link, menu)
            self.assertContains(self.client.get(reverse(start)), link)

    def test_unused_categories_only_on_the_entries_that_have_them(self):
        new = self.client.get(reverse('books:entry_new'))
        self.assertNotContains(new, 'value="RENT"')
        self.assertContains(new, 'value="PURCHASES"')
        old = Entry.objects.create(book=self.book, kind=EXPENSE, date=datetime.date(2021, 1, 1), counterparty='ΕΝΟΙΚΙΟ', net_amount=Decimal('9'))
        old.lines.create(category='RENT', net=Decimal('9'))
        edit = self.client.get(reverse('books:entry_edit', args=[old.id]))
        self.assertContains(edit, 'value="RENT" selected')
        self.assertNotContains(edit, 'value="EFKA"')
        self.assertContains(self.client.get(reverse('books:entries')), 'value="RENT"')
