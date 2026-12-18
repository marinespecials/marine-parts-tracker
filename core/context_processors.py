from django.db.models import Count, F, Q


def nav_counts(request):
    """Small numbers shown next to sidebar links (active orders, low stock, overdue invoices).
    Two cheap COUNT queries, and only for signed-in pages."""
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {}
    from finance.models import Invoice
    from tracker.models import InventoryItem

    counts = Invoice.objects.aggregate(
        active_orders=Count('id', filter=Q(status__in=['PENDING', 'PROCESSING'])),
        overdue=Count('id', filter=Q(status='OVERDUE')),
    )
    counts['low_stock'] = InventoryItem.objects.filter(quantity__lte=F('reorder_level')).count()
    from tracker.roles import ADMIN, TECHNICIAN, user_role
    role = user_role(request.user)
    from django.db.models import Q as _Q
    from django.utils import timezone
    from jobs.models import Bill, Job
    today = timezone.localdate()
    jobs, bills = Job.objects.exclude(status=Job.CANCELLED), Bill.objects.filter(paid_on__isnull=True, due_date__lte=today)
    if role == TECHNICIAN:
        jobs, bills = jobs.filter(engineer=request.user), bills.filter(engineer=request.user)
    counts['jobs_urgent'] = jobs.filter(
        _Q(status=Job.SCHEDULED, date__lte=today)
        | _Q(price__gt=0, client_paid_on__isnull=True, payment_due__lt=today)).count() + bills.count()
    if role != TECHNICIAN:
        from scans.models import ScanDoc
        counts['scans_waiting'] = ScanDoc.objects.filter(status=ScanDoc.NEW).count()
    return {'nav_counts': counts, 'role': role, 'can_money': role != TECHNICIAN, 'is_admin': role == ADMIN}
