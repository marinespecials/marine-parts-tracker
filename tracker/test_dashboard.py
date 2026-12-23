"""The dashboard shows the books' real month, what waits in myDATA, and the person's own name."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from books.models import Book, Entry, EntryLine, MyDataDoc
from tracker.roles import ADMIN, TECHNICIAN, set_role


class DashboardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('boss', password='pw-for-tests-123')
        set_role(self.user, ADMIN)
        self.client.force_login(self.user)
        self.book = Book.objects.create(short_name='Test', tax_id='000000001')
        self.today = timezone.localdate()

    def entry(self, kind, net, date=None):
        e = Entry.objects.create(book=self.book, kind=kind, date=date or self.today, net_amount=Decimal(net))
        EntryLine.objects.create(entry=e, category='', net=Decimal(net))

    def test_month_comes_from_the_books(self):
        self.entry('IN', '1000')
        self.entry('IN', '250.50')
        self.entry('OUT', '300')
        self.entry('IN', '9999', self.today.replace(year=self.today.year - 1))  # same month, last year
        month = self.client.get(reverse('app_hub')).context['books_month']
        self.assertEqual((month['income'], month['expenses'], month['result']),
                         (Decimal('1250.50'), Decimal('300'), Decimal('950.50')))

    def test_chart_covers_the_last_twelve_months(self):
        last_year = self.today.replace(year=self.today.year - 1, day=1)
        self.entry('IN', '100')
        self.entry('OUT', '40')
        self.entry('IN', '9999', last_year)  # same month last year: just outside the twelve
        months = self.client.get(reverse('app_hub')).context['books_months']
        self.assertEqual(len(months['labels']), 12)
        self.assertEqual((sum(months['income']), months['income'][-1], months['expenses'][-1]), (100, 100, 40))

    def test_mydata_tile_counts_only_documents_to_check(self):
        for mark, status in (('1', 'OUTSIDE'), ('2', 'OUTSIDE'), ('3', 'LINKED'), ('4', 'SKIPPED')):
            MyDataDoc.objects.create(book=self.book, direction='PURCHASES', mark=mark, invoice_type='1.1',
                                     kind='OUT', date=self.today, status=status)
        response = self.client.get(reverse('app_hub'))
        self.assertEqual(response.context['mydata']['to_check'], 2)
        self.assertContains(response, reverse('books:mydata') + '#outside')

    def test_technician_sees_no_money(self):
        tech = User.objects.create_user('tech', password='pw-for-tests-123')
        set_role(tech, TECHNICIAN)
        self.client.force_login(tech)
        response = self.client.get(reverse('app_hub'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('books_month', response.context)
        self.assertNotIn('books_months', response.context)
        self.assertNotContains(response, reverse('books:overview'))
        self.assertNotContains(response, reverse('books:mydata'))

    def test_admin_sets_a_name_and_it_shows_in_the_top_bar(self):
        self.client.post(reverse('team'), {'action': 'update', 'user_id': self.user.id, 'role': ADMIN,
                                           'is_active': '1', 'first_name': 'Γιώργος'})
        self.assertContains(self.client.get(reverse('app_hub')), '<span class="user-name">Γιώργος</span>', html=True)

    def test_update_without_a_name_keeps_it(self):
        self.user.first_name = 'Γιώργος'
        self.user.save()
        self.client.post(reverse('team'), {'action': 'update', 'user_id': self.user.id, 'is_active': '1'})
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Γιώργος')
