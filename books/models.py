"""Βιβλίο Εσόδων-Εξόδων: the two simplified books (Θανάσης, Σπύρος), one entry per document."""
from decimal import Decimal

from django.db import models
from django.db.models import Count, F, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

INCOME, EXPENSE = 'IN', 'OUT'
KIND_CHOICES = [(INCOME, _('Income')), (EXPENSE, _('Expense'))]

# Category codes. The SoftOne/Epsilon column names map onto these (see books/parser.py).
INCOME_CATEGORIES = [
    ('SALES', _('Sales of goods')),
    ('SALES_RETAIL', _('Retail sales')),
    ('SALES_EU', _('Sales to EU')),
    ('SERVICES', _('Services provided')),
    ('OTHER_INCOME', _('Other income')),
]
EXPENSE_CATEGORIES = [
    ('PURCHASES', _('Purchases of goods')),
    ('PURCHASES_EU', _('Intra-EU purchases')),
    ('SERVICES_RECEIVED', _('Services received')),
    ('EXPENSES_VAT', _('Expenses (VAT deductible)')),
    ('EXPENSES_NO_VAT', _('Expenses (no VAT deduction)')),
    ('RENT', _('Rent')),
    ('EFKA', _('EFKA contributions')),
    ('FIXED_ASSETS', _('Fixed assets')),
    ('DEPRECIATION', _('Depreciation')),
    ('OTHER_EXPENSE', _('Other expense')),
]
# Not used since 2021: old entries keep them, but new entries don't offer them.
RETIRED_CATEGORIES = {'SALES_RETAIL', 'SERVICES_RECEIVED', 'RENT', 'EFKA', 'DEPRECIATION'}
CATEGORY_CHOICES = INCOME_CATEGORIES + EXPENSE_CATEGORIES
CATEGORY_KIND = {**{c: INCOME for c, _l in INCOME_CATEGORIES}, **{c: EXPENSE for c, _l in EXPENSE_CATEGORIES}}
VAT_RATES = [24, 13, 6, 0]

SOURCE_CHOICES = [
    ('IMPORT', _('Imported book')),
    ('MANUAL', _('Typed in')),
    ('MYDATA', _('From myDATA')),
]


class Book(models.Model):
    """One of the two businesses. Created from the header of an imported book (ΑΦΜ)."""
    tax_id = models.CharField(_('ΑΦΜ'), max_length=20, unique=True)
    owner_name = models.CharField(_('Owner'), max_length=255)
    short_name = models.CharField(_('Short name'), max_length=60,
                                  help_text=_('Shown in menus, e.g. "Θανάσης"'))
    tax_office = models.CharField(_('ΔΟΥ'), max_length=100, blank=True, default='')
    address = models.CharField(_('Address'), max_length=255, blank=True, default='')
    payments_from = models.DateField(null=True, blank=True, help_text='Documents from this day on count as unpaid until '
                                     'marked as paid; older ones count as settled. Empty: payments are not followed yet.')

    class Meta:
        ordering = ['short_name']

    def save(self, *args, **kwargs):
        if self._state.adding and not self.payments_from:  # a new book follows payments like the others
            self.payments_from = Book.objects.exclude(payments_from=None).values_list('payments_from', flat=True).first()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.short_name


class EntryQuerySet(models.QuerySet):
    def unpaid(self):
        """Documents of a client or supplier, not marked as paid, since the day payments are followed."""
        return (self.filter(paid_on__isnull=True, date__gte=F('book__payments_from'))
                .exclude(customer__isnull=True, supplier__isnull=True))

    def owed(self):
        sums = self.aggregate(n=Count('id'), net=Sum('net_amount'), vat=Sum('vat_amount'))
        return {'n': sums['n'], 'total': (sums['net'] or Decimal('0.00')) + (sums['vat'] or Decimal('0.00'))}


class Entry(models.Model):
    """One document in the book (invoice, receipt, credit note, ΕΦΚΑ payment...)."""
    book = models.ForeignKey(Book, on_delete=models.PROTECT, related_name='entries')
    kind = models.CharField(max_length=3, choices=KIND_CHOICES, db_index=True)
    date = models.DateField(db_index=True)
    document = models.CharField(_('Document'), max_length=60, blank=True, default='',
                                help_text=_('Series and number, e.g. ΤΔΑ142'))
    counterparty = models.CharField(_('Client / supplier'), max_length=255, blank=True, default='')
    customer = models.ForeignKey('tracker.Customer', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='book_entries')
    supplier = models.ForeignKey('tracker.Supplier', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='book_entries')
    branch = models.CharField(max_length=40, blank=True, default='')
    net_amount = models.DecimalField(_('Net'), max_digits=12, decimal_places=2, default=Decimal('0.00'))
    vat_amount = models.DecimalField(_('VAT'), max_digits=12, decimal_places=2, default=Decimal('0.00'))
    mark = models.CharField(_('ΜΑΡΚ'), max_length=20, blank=True, default='')
    paid_on = models.DateField(_('Paid on'), null=True, blank=True)
    drive_url = models.URLField(_('PDF link'), max_length=500, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default='MANUAL')
    import_key = models.CharField(max_length=64, unique=True, null=True, blank=True,
                                  help_text='Fingerprint of an imported row; re-importing a file skips it.')
    created_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    objects = EntryQuerySet.as_manager()

    class Meta:
        ordering = ['-date', '-id']
        verbose_name_plural = 'entries'
        indexes = [models.Index(fields=['book', 'kind', 'date'])]

    @property
    def total(self):
        return self.net_amount + self.vat_amount

    @property
    def is_unpaid(self):
        """The same rule as EntryQuerySet.unpaid(), for one loaded entry."""
        start = self.book.payments_from
        return bool(not self.paid_on and start and self.date >= start and (self.customer_id or self.supplier_id))

    @property
    def is_income(self):
        return self.kind == INCOME

    def recalc_net(self):
        self.net_amount = self.lines.aggregate(t=Sum('net'))['t'] or Decimal('0.00')

    def __str__(self):
        return f"{self.date} {self.document} {self.counterparty}"


class NameAlias(models.Model):
    """Another name the book uses for a client or supplier (e.g. an old company name, or a merged duplicate).
    New book entries with this name are linked to the same card."""
    kind = models.CharField(max_length=3, choices=KIND_CHOICES)
    name_key = models.CharField(max_length=255, help_text='Normalised name (upper case, no accents or spaces)')
    name = models.CharField(max_length=255)
    customer = models.ForeignKey('tracker.Customer', on_delete=models.CASCADE, null=True, blank=True,
                                 related_name='book_aliases')
    supplier = models.ForeignKey('tracker.Supplier', on_delete=models.CASCADE, null=True, blank=True,
                                 related_name='book_aliases')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['kind', 'name_key'], name='unique_alias_per_kind')]

    def __str__(self):
        return self.name


class EntryLine(models.Model):
    """The amount of one column of the book (e.g. 'Πωλήσεις εμπορευμάτων 24%')."""
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name='lines')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    vat_rate = models.PositiveSmallIntegerField(null=True, blank=True)
    net = models.DecimalField(max_digits=12, decimal_places=2)
    column = models.CharField(max_length=80, blank=True, default='',
                              help_text='Column name in the original book')

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"{self.get_category_display()} {self.net}"


# ---------------------------------------------------------------- myDATA (AADE)

class MyDataDoc(models.Model):
    """One document as AADE's myDATA has it, for one of the two businesses. Fetched documents are kept
    (with their lines) even when they are not, or not yet, in the book: the lines feed the price history."""
    SALES, PURCHASES = 'SALES', 'PURCHASES'
    DIRECTIONS = [(SALES, _('Issued by us')), (PURCHASES, _('Received'))]
    # what happened to it in the book
    CREATED, LINKED, OUTSIDE, SKIPPED, CANCELLED = 'CREATED', 'LINKED', 'OUTSIDE', 'SKIPPED', 'CANCELLED'

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name='mydata_docs')
    direction = models.CharField(max_length=10, choices=DIRECTIONS)
    mark = models.CharField(max_length=20, unique=True)
    invoice_type = models.CharField(max_length=10)
    kind = models.CharField(max_length=3, choices=KIND_CHOICES, help_text='Income or expense for our book')
    date = models.DateField(db_index=True)
    series = models.CharField(max_length=50, blank=True, default='')
    number = models.CharField(max_length=50, blank=True, default='')
    other_vat = models.CharField(max_length=20, blank=True, default='', help_text='ΑΦΜ of the client / supplier')
    other_name = models.CharField(max_length=255, blank=True, default='')
    net = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    vat = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    gross = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    pdf_url = models.URLField(max_length=500, blank=True, default='')
    cancelled = models.BooleanField(default=False)
    status = models.CharField(max_length=10, blank=True, default='', db_index=True)
    entry = models.ForeignKey(Entry, on_delete=models.SET_NULL, null=True, blank=True, related_name='mydata_docs')
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-date', '-id']

    def __str__(self):
        return f'{self.date} {self.series}{self.number} {self.other_name}'

    @property
    def document(self):
        return f'{self.series}{self.number}'.strip()[:60]


class MyDataLine(models.Model):
    """One line of a myDATA document: what was bought or sold, how many, for how much."""
    doc = models.ForeignKey(MyDataDoc, on_delete=models.CASCADE, related_name='lines')
    line_no = models.PositiveIntegerField(default=0)
    item_code = models.CharField(max_length=100, blank=True, default='')
    description = models.CharField(max_length=300, blank=True, default='')
    key = models.CharField(max_length=300, blank=True, default='', db_index=True,
                           help_text='Description in capitals without accents or extra spaces, to group the same part')
    quantity = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    net = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    vat = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    vat_rate = models.PositiveSmallIntegerField(null=True, blank=True)
    category = models.CharField(max_length=20, blank=True, default='', help_text='Book category for this line')

    class Meta:
        ordering = ['doc', 'line_no']

    @property
    def unit_price(self):
        if self.quantity:
            return (self.net / self.quantity).quantize(Decimal('0.01'))
        return None


class MyDataSync(models.Model):
    """How far each business has been fetched, per direction."""
    book = models.ForeignKey(Book, on_delete=models.CASCADE)
    direction = models.CharField(max_length=10, choices=MyDataDoc.DIRECTIONS)
    fetched_until = models.DateField(null=True, blank=True)
    last_run = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['book', 'direction'], name='one_sync_per_book_direction')]
