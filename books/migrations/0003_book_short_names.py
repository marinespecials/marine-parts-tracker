from django.db import migrations

NAMES = {'052348493': 'Θανάσης', '047686555': 'Σπύρος'}


def rename(apps, schema_editor):
    """Books imported before were named from the owner's name ('Αθανασιος'); use the names people use,
    unless the book was already renamed by hand."""
    Book = apps.get_model('books', 'Book')
    for book in Book.objects.filter(tax_id__in=NAMES):
        last = (book.owner_name.split() or [''])[-1].title()
        automatic = {last, last[:-1] + 'ς' if last.endswith('σ') else last, book.tax_id}
        if book.short_name in automatic:
            book.short_name = NAMES[book.tax_id]
            book.save(update_fields=['short_name'])


class Migration(migrations.Migration):
    dependencies = [('books', '0002_name_alias')]
    operations = [migrations.RunPython(rename, migrations.RunPython.noop)]
