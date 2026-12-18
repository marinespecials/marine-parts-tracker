"""Scan inbox: a scanned stack is cut into documents, each gets its details, then it is filed in Google Drive.

The PDFs stay in the database only while they wait in the inbox; once a document is filed in Drive its
bytes are removed here, so the free database does not fill up."""
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

SUPPLIER, SALES, RECEIPT = 'SUPPLIER', 'SALES', 'RECEIPT'
DOC_TYPES = [(SUPPLIER, _('Supplier invoice')), (SALES, _('Our sales invoice')), (RECEIPT, _('Receipt / bill'))]
# folder names in Drive, kept in Greek like the rest of the company files
FOLDER_FOR_TYPE = {SUPPLIER: 'Προμηθευτές', SALES: 'Πωλήσεις', RECEIPT: 'Αποδείξεις'}


class ScanBatch(models.Model):
    """One uploaded stack. Pages are checked a few at a time (the live server stops long requests)."""
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(default=timezone.now)
    filename = models.CharField(max_length=255, blank=True, default='')
    pdf = models.BinaryField(editable=False)
    page_count = models.PositiveIntegerField(default=0)
    each_page_separate = models.BooleanField(default=False)
    pages = models.JSONField(default=list, help_text='Per page: {"blank": bool}')
    groups = models.JSONField(default=list, help_text='Documents still to cut out, as page lists')
    done = models.BooleanField(default=False)

    def __str__(self):
        return self.filename or f'Scan {self.id}'


class ScanDoc(models.Model):
    NEW, FILED = 'NEW', 'FILED'

    batch = models.ForeignKey(ScanBatch, on_delete=models.SET_NULL, null=True, blank=True, related_name='docs')
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    pdf = models.BinaryField(editable=False, null=True)
    thumb = models.BinaryField(editable=False, null=True)
    pages = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=6, default=NEW, db_index=True)

    doc_type = models.CharField(max_length=10, choices=DOC_TYPES, blank=True, default='')
    book = models.ForeignKey('books.Book', on_delete=models.SET_NULL, null=True, blank=True)
    date = models.DateField(null=True, blank=True)
    supplier = models.ForeignKey('tracker.Supplier', on_delete=models.SET_NULL, null=True, blank=True, related_name='scans')
    customer = models.ForeignKey('tracker.Customer', on_delete=models.SET_NULL, null=True, blank=True, related_name='scans')
    party_name = models.CharField(max_length=255, blank=True, default='')
    document_no = models.CharField(max_length=60, blank=True, default='')
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    mark = models.CharField(max_length=20, blank=True, default='')
    qr_text = models.TextField(blank=True, default='')
    entry = models.ForeignKey('books.Entry', on_delete=models.SET_NULL, null=True, blank=True, related_name='scans')

    drive_file_id = models.CharField(max_length=100, blank=True, default='')
    drive_url = models.URLField(max_length=500, blank=True, default='')
    file_name = models.CharField(max_length=255, blank=True, default='')
    folder_path = models.CharField(max_length=255, blank=True, default='')
    filed_at = models.DateTimeField(null=True, blank=True)
    filed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['created_at', 'position', 'id']

    def __str__(self):
        return self.file_name or f'Document {self.id}'

    @property
    def who(self):
        if self.supplier_id:
            return self.supplier.name
        if self.customer_id:
            return self.customer.name
        return self.party_name

    @property
    def ready(self):
        """Enough details to give the file a clear name and folder."""
        return bool(self.doc_type and self.date and self.who)


class DriveConnection(models.Model):
    """The Google account the scans are filed in (one for the company). The app only has access to the
    files and folders it creates itself (Google's 'drive.file' permission), not the rest of the Drive."""
    refresh_token = models.TextField()
    email = models.CharField(max_length=255, blank=True, default='')
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    connected_at = models.DateTimeField(default=timezone.now)


class DriveFolder(models.Model):
    """Folder ids the app already made, by path, so each folder is created once."""
    path = models.CharField(max_length=255, unique=True)
    folder_id = models.CharField(max_length=100)
