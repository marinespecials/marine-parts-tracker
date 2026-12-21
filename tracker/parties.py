"""Removing old clients and suppliers without losing history.

A card with nothing attached is deleted. A card with history (book entries, invoices, orders, purchase
orders, prices, jobs) is hidden instead: it disappears from lists and pickers, but the books and old
documents still show its name and totals, and it can be brought back. Deleting such a card would
break that history (deleting a client in Django would even delete its invoices)."""
from django.db import transaction

from .models import Customer, Supplier


def usage(party):
    """What is attached to the card, as {label key: count}, only non-zero counts."""
    from finance.models import Invoice, PriceRecord
    if isinstance(party, Customer):
        counts = {
            'book_entries': party.book_entries.count(),
            'invoices': Invoice.objects.filter(customer=party).count(),
            'prices': PriceRecord.objects.filter(customer=party).count(),
            'parts': party.inventoryitem_set.count(),
            'jobs': party.jobs.count(),
        }
    else:
        counts = {
            'book_entries': party.book_entries.count(),
            'invoices': Invoice.objects.filter(supplier=party).count(),
            'purchase_orders': party.purchaseorder_set.count(),
            'prices': party.prices.count(),
        }
    return {k: v for k, v in counts.items() if v}


@transaction.atomic
def remove(party):
    """Delete the card if nothing is attached, else hide it. Returns 'deleted' or 'hidden'."""
    if usage(party):
        if not party.archived:
            party.archived = True
            party.save(update_fields=['archived'])
        return 'hidden'
    party.delete()
    return 'deleted'


def restore(party):
    if party.archived:
        party.archived = False
        party.save(update_fields=['archived'])


def remove_many(model, ids):
    """Returns (deleted, hidden) counts."""
    deleted = hidden = 0
    for party in model.objects.filter(pk__in=ids):
        if remove(party) == 'deleted':
            deleted += 1
        else:
            hidden += 1
    return deleted, hidden
