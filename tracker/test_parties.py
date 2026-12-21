import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from books.linking import link_entries
from books.models import EXPENSE, INCOME, Book, Entry
from finance.models import Invoice
from tracker.models import Customer, Supplier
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
        self.assertNotContains(self.client.get(reverse('supplier_list')), 'OLD SUPPLIER')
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
