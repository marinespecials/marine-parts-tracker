import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from books.models import EXPENSE, INCOME, Book, Entry
from finance.models import ClientFinancialProfile
from tracker.models import Customer, Supplier
from tracker.roles import TECHNICIAN, set_role


class PaymentTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user('boss', password='correct-horse-battery', is_superuser=True))
        self.today = timezone.localdate()
        self.book = Book.objects.create(tax_id='111111111', owner_name='A', short_name='Θανάσης')
        self.other = Book.objects.create(tax_id='222222222', owner_name='B', short_name='Σπύρος')
        self.c = Customer.objects.create(name='BLUE')
        self.s = Supplier.objects.create(name='JABSCO')
        self.old = self.add('OLD1', 400, 1000)
        self.a = self.add('A1', 60, 100, vat=24)
        self.b = self.add('B2', 10, 50, book=self.other)
        self.credit = self.add('PT3', 5, -20)
        self.buy = self.add('S4', 20, 70, kind=EXPENSE)
        self.nobody = Entry.objects.create(book=self.book, kind=EXPENSE, date=self.today, counterparty='ΕΦΚΑ', net_amount=9)
        self.page, self.mark = reverse('books:payments'), reverse('books:mark_paid')
        self.card = reverse('books:party', args=['clients', self.c.id])

    def add(self, doc, days_ago, net, vat=0, kind=INCOME, book=None):
        party = {'customer': self.c} if kind == INCOME else {'supplier': self.s}
        return Entry.objects.create(book=book or self.book, kind=kind, document=doc, counterparty='x', net_amount=Decimal(net),
                                    vat_amount=Decimal(vat), date=self.today - datetime.timedelta(days=days_ago), **party)

    def start(self, days_ago=100):
        return self.client.post(self.page, {'payments_from': (self.today - datetime.timedelta(days=days_ago)).isoformat()})

    def pay(self, *entries, action='paid', day=None):
        return self.client.post(self.mark, {'ids': [e.id for e in entries], 'action': action,
                                            'paid_on': (day or self.today).isoformat()}, follow=True)

    def test_nothing_is_owed_until_a_start_day_is_chosen(self):
        self.assertEqual(Entry.objects.unpaid().count(), 0)
        self.assertContains(self.client.get(self.page), 'name="payments_from"')
        self.assertIsNone(self.client.get(reverse('app_hub')).context['owed'])
        self.assertNotContains(self.client.get(self.card), 'name="ids"')
        self.client.post(self.page, {'payments_from': (self.today + datetime.timedelta(days=1)).isoformat()})
        self.client.post(self.page, {'payments_from': 'x'})
        self.assertFalse(Book.objects.exclude(payments_from=None).exists())

    def test_totals_credit_notes_and_books(self):
        self.start()
        ctx = self.client.get(self.page).context
        self.assertEqual(ctx['clients'], {'n': 3, 'total': Decimal('154')})     # 124 + 50 - 20, without the old one
        self.assertEqual(ctx['suppliers'], {'n': 1, 'total': Decimal('70')})    # not the line without a supplier
        self.assertEqual(self.client.get(self.page, {'book': self.other.id}).context['clients']['total'], Decimal('50'))
        hub = self.client.get(reverse('app_hub')).context['owed']
        self.assertEqual((hub['clients']['total'], hub['suppliers']['total']), (Decimal('154'), Decimal('70')))
        # one rule in the query and on a loaded entry
        self.assertEqual({e.id for e in Entry.objects.all() if e.is_unpaid},
                         set(Entry.objects.unpaid().values_list('id', flat=True)))

    def test_past_the_payment_terms_of_the_client(self):
        self.start()
        self.assertEqual(self.client.get(self.page).context['late'], {'n': 1, 'total': Decimal('124')})
        ClientFinancialProfile.objects.create(customer=self.c, payment_terms_days=90)
        self.assertEqual(self.client.get(self.page).context['late']['n'], 0)

    def test_mark_paid_and_undo(self):
        self.start()
        day = self.today - datetime.timedelta(days=3)
        self.pay(self.a, self.b, day=day)
        self.a.refresh_from_db()
        self.assertEqual(self.a.paid_on, day)
        self.assertEqual(self.client.get(self.page).context['clients']['total'], Decimal('-20'))
        self.assertContains(self.client.get(self.page, {'show': 'PAID'}), 'A1')
        self.pay(self.a, self.credit)                       # an earlier payment date is kept
        self.a.refresh_from_db()
        self.assertEqual(self.a.paid_on, day)
        self.pay(self.a, action='unpaid')
        self.a.refresh_from_db()
        self.assertIsNone(self.a.paid_on)
        self.start(5)                                       # moving the day loses no marks
        self.b.refresh_from_db()
        self.assertEqual(self.b.paid_on, day)

    def test_bad_requests_change_nothing(self):
        self.start()
        self.pay(self.a, day=self.today + datetime.timedelta(days=2))
        self.client.post(self.mark, {'action': 'paid', 'paid_on': self.today.isoformat()})
        self.client.post(self.mark, {'ids': ['x', self.a.id], 'action': 'paid', 'paid_on': ''})
        self.assertEqual(self.client.get(self.mark).status_code, 405)
        self.assertFalse(Entry.objects.exclude(paid_on=None).exists())

    def test_card_list_and_entries_show_it(self):
        self.start()
        card = self.client.get(self.card)
        self.assertEqual((card.context['owed']['n'], card.context['owed']['total'], card.context['owed']['oldest']),
                         (3, Decimal('154'), self.a.date))
        self.assertContains(card, 'data-amount="124.00"')   # a dot, also in Greek
        self.assertContains(card, f'{self.page}?show=IN&q=BLUE')
        self.assertEqual(self.client.get(self.page, {'q': 'blue'}).context['page'].paginator.count, 3)
        row = self.client.get(reverse('books:parties', args=['clients'])).context['page'].object_list[0]
        self.assertEqual((row.owed, row.n), (Decimal('154'), 4))
        entries = reverse('books:entries')
        self.assertEqual(self.client.get(entries, {'pay': 'unpaid'}).context['page'].paginator.count, 4)
        self.pay(self.a)
        self.assertEqual(self.client.get(entries, {'pay': 'paid'}).context['page'].paginator.count, 1)
        for show in ('OUT', 'PAID', 'nonsense'):
            self.assertEqual(self.client.get(self.page, {'show': show, 'q': 'a1'}).status_code, 200)

    def test_new_book_follows_too_and_technicians_stay_out(self):
        self.start()
        new = Book.objects.create(tax_id='3', owner_name='C', short_name='C')
        self.assertEqual(new.payments_from, self.today - datetime.timedelta(days=100))
        tech = User.objects.create_user('tech', password='correct-horse-battery')
        set_role(tech, TECHNICIAN)
        self.client.force_login(tech)
        self.assertEqual(self.client.get(self.page).status_code, 302)
        self.pay(self.a)
        self.a.refresh_from_db()
        self.assertIsNone(self.a.paid_on)
