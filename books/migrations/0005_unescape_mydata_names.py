import html

from django.db import migrations


def unescape_names(apps, schema_editor):
    """Names some myDATA providers sent escaped twice ('SAIL &amp; SOLAR'): show them as written."""
    for app, model, field in (('books', 'MyDataDoc', 'other_name'), ('books', 'MyDataLine', 'description'),
                              ('tracker', 'Customer', 'name'), ('tracker', 'Supplier', 'name')):
        Model = apps.get_model(app, model)
        for obj in Model.objects.filter(**{f'{field}__contains': '&'}).only('id', field):
            fixed = html.unescape(getattr(obj, field))
            if fixed == getattr(obj, field):
                continue
            if model == 'Customer' and Model.objects.filter(name=fixed).exists():
                continue   # client names are unique: leave it for a merge on the card
            Model.objects.filter(pk=obj.pk).update(**{field: fixed})


class Migration(migrations.Migration):
    dependencies = [('books', '0004_mydata'), ('tracker', '0016_hide_old_parties')]
    operations = [migrations.RunPython(unescape_names, migrations.RunPython.noop)]
