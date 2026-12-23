import re
from decimal import Decimal

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


# One category list shared by the warehouse, the client catalog and the master price list.
PART_CATEGORIES = [
    ('General', _('General Hardware')),
    ('Engine Spares', _('Engine Spares')),
    ('Filters', _('Filters & Separators')),
    ('Pumps', _('Pumps & Impellers')),
    ('Valves', _('Valves & Plumbing')),
    ('Hoses & Fittings', _('Hoses & Fittings')),
    ('Seals & Bearings', _('Seals & Bearings')),
    ('Electrical', _('Electrical & Batteries')),
    ('Anodes', _('Anodes & Corrosion')),
    ('Lubricants', _('Oils & Lubricants')),
    ('Safety', _('Safety Equipment')),
]

# Keyword rules used to suggest a category from a part's name/code (English + Greek).
# Order matters: the first matching rule wins ("oil filter" is a Filter, not a Lubricant).
CATEGORY_KEYWORDS = [
    ('Filters', ['filter', 'φίλτρ', 'φιλτρ', 'separator', 'racor', 'strainer']),
    ('Pumps', ['pump', 'impeller', 'αντλ', 'φτερωτ']),
    ('Anodes', ['anode', 'zinc', 'ψευδαργ', 'ανόδι', 'ανοδι']),
    ('Seals & Bearings', ['seal', 'o-ring', 'oring', 'o ring', 'bearing', 'τσιμουχ', 'τσιμούχ', 'ρουλεμ', 'φλάντζ', 'φλαντζ', 'gasket', 'packing']),
    ('Valves', ['valve', 'βαλβ', 'βάνα', 'βανα', 'ball cock', 'seacock', 'check valve']),
    ('Hoses & Fittings', ['hose', 'fitting', 'clamp', 'σωλ', 'coupling', 'elbow', 'nipple', 'adapter', 'connector', 'σφιγκτ']),
    ('Electrical', ['battery', 'μπαταρ', 'cable', 'καλώδ', 'καλωδ', 'fuse', 'relay', 'switch', 'alternator', 'δυναμ',
                    'starter', 'μίζα', 'μιζα', 'charger', 'inverter', 'led', 'lamp', 'bulb', 'λάμπ', 'λαμπ', 'breaker',
                    'wire', 'sensor', 'αισθητ', 'solenoid', 'victron', 'volt', 'amper']),
    ('Engine Spares', ['piston', 'injector', 'μπεκ', 'belt', 'ιμάντ', 'ιμαντ', 'thermostat', 'θερμοστ', 'turbo',
                       'liner', 'cylinder', 'κύλινδ', 'κυλινδ', 'crank', 'camshaft', 'glow plug', 'spark plug',
                       'μπουζ', 'rocker', 'exhaust', 'εξατμ', 'heat exchanger', 'yanmar', 'volvo', 'mtu', 'caterpillar', 'cummins']),
    ('Lubricants', ['oil', 'λάδι', 'λαδι', 'grease', 'γράσ', 'γρασ', 'lubric', 'coolant', 'antifreeze', 'αντιψυκτ']),
    ('Safety', ['life jacket', 'lifejacket', 'σωσίβ', 'σωσιβ', 'flare', 'extinguisher', 'πυροσβεστ', 'epirb', 'buoy',
                'raft', 'σχεδί', 'first aid', 'harness']),
]


def _keyword_pattern(word):
    # Latin keywords must start a word ("led" matches "LED lamp", not "sealed");
    # Greek keywords are stems, so they may appear anywhere.
    return re.compile((r'\b' if word.isascii() else '') + re.escape(word))


_CATEGORY_PATTERNS = [(cat, [_keyword_pattern(w) for w in words]) for cat, words in CATEGORY_KEYWORDS]


def guess_category(*texts):
    """Suggest a category from part name / code. Returns 'General' when nothing matches."""
    haystack = ' '.join(t for t in texts if t).lower()
    for category, patterns in _CATEGORY_PATTERNS:
        if any(p.search(haystack) for p in patterns):
            return category
    return 'General'


class Customer(models.Model):
    name = models.CharField(max_length=255, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    # Optional business details (filled in by hand or by the Excel import from the ERP)
    code = models.CharField(max_length=50, blank=True, default='', help_text="Client code in the ERP")
    tax_id = models.CharField(max_length=20, blank=True, default='', help_text="ΑΦΜ")
    tax_office = models.CharField(max_length=100, blank=True, default='', help_text="ΔΟΥ")
    phone = models.CharField(max_length=50, blank=True, default='')
    email = models.CharField(max_length=254, blank=True, default='')
    address = models.CharField(max_length=255, blank=True, default='')
    city = models.CharField(max_length=100, blank=True, default='')
    archived = models.BooleanField(default=False, db_index=True,
                                   help_text='Hidden from lists and pickers; its history stays in the books')

    def __str__(self):
        return self.name


class InventoryItem(models.Model):
    CATEGORY_CHOICES = PART_CATEGORIES
    part_name = models.CharField(max_length=255)
    part_code = models.CharField(max_length=100, blank=True, null=True)
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default='General')
    quantity = models.IntegerField(default=0)
    reorder_level = models.IntegerField(default=5)
    location = models.CharField(max_length=100, default='Piraeus Warehouse')
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    sale_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                     help_text="Selling price to clients (empty = not set yet)")
    supplier = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True)

    @property
    def default_sell_price(self):
        """Price that fills in on orders/invoices: the selling price, or the cost if none is set yet."""
        return self.sale_price if self.sale_price is not None else self.unit_cost

    @property
    def margin_percent(self):
        """Gross margin of the selling price over the cost, e.g. 32 (%). None if it can't be worked out."""
        if self.sale_price is None or not self.sale_price:
            return None
        return round((self.sale_price - Decimal(str(self.unit_cost))) * 100 / self.sale_price, 1)

    @property
    def total_stock_value(self):
        return self.quantity * Decimal(str(self.unit_cost))

    @property
    def is_low_stock(self):
        return self.quantity <= self.reorder_level

    def __str__(self):
        return f"{self.part_name} ({self.location})"


class OrderItem(models.Model):
    """Line items attached to an Order, pulling from Master Inventory."""
    order = models.ForeignKey('finance.Invoice', on_delete=models.CASCADE, related_name='order_items')
    inventory_item = models.ForeignKey(InventoryItem, on_delete=models.SET_NULL, null=True, blank=True)
    description = models.CharField(max_length=255, help_text="Part name if not from inventory")
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    is_packed = models.BooleanField(default=False)

    @property
    def total_price(self):
        return self.quantity * Decimal(str(self.unit_price))

    def __str__(self):
        return f"{self.quantity}x {self.description} for {self.order.invoice_number}"
from django.utils import timezone

class Supplier(models.Model):
    name = models.CharField(max_length=255)
    contact_person = models.CharField(max_length=255, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    phone = models.CharField(max_length=50, blank=True, null=True)
    # Optional business details (by hand or from the Excel import)
    code = models.CharField(max_length=50, blank=True, default='', help_text="Supplier code in the ERP")
    tax_id = models.CharField(max_length=20, blank=True, default='', help_text="ΑΦΜ")
    tax_office = models.CharField(max_length=100, blank=True, default='', help_text="ΔΟΥ")
    address = models.CharField(max_length=255, blank=True, default='')
    city = models.CharField(max_length=100, blank=True, default='')
    archived = models.BooleanField(default=False, db_index=True,
                                   help_text='Hidden from lists and pickers; its history stays in the books')

    def __str__(self):
        return self.name

class PurchaseOrder(models.Model):
    po_number = models.CharField(max_length=50, unique=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.CASCADE)
    issue_date = models.DateField(default=timezone.now)
    status = models.CharField(max_length=20, default='DRAFT')
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)

    def __str__(self):
        return self.po_number

class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, related_name='items', on_delete=models.CASCADE)
    inventory_item = models.ForeignKey('InventoryItem', on_delete=models.SET_NULL, null=True)
    quantity = models.PositiveIntegerField(default=1)
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    @property
    def total_cost(self):
        return self.quantity * Decimal(str(self.unit_cost))

class StockMovement(models.Model):
    """One line per stock change: who, when, how much and why (the part's stock history)."""
    REASON_CHOICES = [
        ('NEW', _('New part')),
        ('SALE', _('Added to order')),
        ('RETURN', _('Returned from order')),
        ('PURCHASE', _('Purchase order received')),
        ('ADJUST', _('Manual adjustment')),
        ('COUNT', _('Stock count')),
        ('EDIT', _('Edited')),
    ]
    item = models.ForeignKey(InventoryItem, on_delete=models.CASCADE, related_name='movements')
    change = models.IntegerField()
    quantity_after = models.IntegerField()
    reason = models.CharField(max_length=20, choices=REASON_CHOICES)
    note = models.CharField(max_length=255, blank=True, default='')
    user = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.item.part_name}: {self.change:+d} ({self.reason})"


class ActivityLog(models.Model):
    """Who did what, shown on the Activity page."""
    ACTION_LABELS = {
        'order_created': _('Created order'),
        'order_deleted': _('Deleted order'),
        'order_status': _('Changed order status'),
        'order_invoiced': _('Converted order to invoice'),
        'invoice_created': _('Created invoice'),
        'invoice_updated': _('Updated invoice'),
        'invoice_deleted': _('Deleted invoice'),
        'part_created': _('Added part'),
        'part_updated': _('Edited part'),
        'part_deleted': _('Deleted part'),
        'stock_count': _('Counted stock'),
        'po_created': _('Created purchase order'),
        'po_received': _('Received purchase order'),
        'po_deleted': _('Deleted purchase order'),
        'supplier_created': _('Added supplier'),
        'price_logged': _('Logged price'),
        'signed_in': _('Signed in'),
        'sign_in_locked': _('Sign-in locked for 15 minutes after wrong attempts'),
        'two_step_on': _('Turned on two-step sign-in'),
        'two_step_off': _('Turned off two-step sign-in'),
        'two_step_codes': _('Made new recovery codes'),
        'two_step_reset': _('Turned off two-step sign-in for someone who lost the phone'),
        'password_changed': _('Changed own password'),
        'user_created': _('Added team member'),
        'user_updated': _('Changed team member'),
        'data_import': _('Imported Excel file'),
        'book_entry_created': _('Added book entry'),
        'book_entry_updated': _('Edited book entry'),
        'book_entry_deleted': _('Deleted book entry'),
        'book_import': _('Imported income/expenses book'),
        'party_merged': _('Joined client/supplier cards'),
        'job_created': _('Added job'),
        'job_updated': _('Updated job'),
        'job_deleted': _('Deleted job'),
        'bill_saved': _('Saved payment reminder'),
        'payments_start': _('Set the start date for payments'),
        'payment_marked': _('Marked documents as paid'),
        'payment_unmarked': _('Marked documents as unpaid'),
        'party_removed': _('Removed client/supplier cards'),
        'mydata_fetch': _('Fetched documents from myDATA'),
    }
    user = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=40)
    target = models.CharField(max_length=255, blank=True, default='')
    url = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    @property
    def action_label(self):
        return self.ACTION_LABELS.get(self.action, self.action)

    def __str__(self):
        return f"{self.user} {self.action} {self.target}"



class SupplierPrice(models.Model):
    """What a supplier charges us for one item. Same item, many suppliers — compare and buy from the best."""
    item = models.ForeignKey(InventoryItem, on_delete=models.CASCADE, related_name='supplier_prices')
    supplier = models.ForeignKey(Supplier, on_delete=models.CASCADE, related_name='prices')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default='EUR')
    supplier_code = models.CharField(max_length=100, blank=True, default='', help_text="The supplier's own part number")
    lead_time_days = models.PositiveIntegerField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['price']
        constraints = [models.UniqueConstraint(fields=['item', 'supplier'], name='one_price_per_supplier_per_item')]

    def __str__(self):
        return f"{self.item.part_name} @ {self.supplier.name}: {self.price} {self.currency}"
