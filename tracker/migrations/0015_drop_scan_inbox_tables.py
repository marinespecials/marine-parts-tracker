"""The web Scan inbox was removed (the desktop Marine Specials ERP does the splitting and naming).
Drop its tables and its bookkeeping rows, wherever they were created."""
from django.db import migrations

TABLES = ['scans_scandoc', 'scans_scanbatch', 'scans_driveconnection', 'scans_drivefolder']


def drop_scans(apps, schema_editor):
    conn = schema_editor.connection
    existing = set(conn.introspection.table_names())
    with conn.cursor() as cur:
        for table in TABLES:  # scandoc first: it points at scanbatch
            if table in existing:
                cur.execute(f'DROP TABLE {schema_editor.quote_name(table)}')
        cur.execute("DELETE FROM auth_permission WHERE content_type_id IN "
                    "(SELECT id FROM django_content_type WHERE app_label = 'scans')")
        cur.execute("DELETE FROM django_content_type WHERE app_label = 'scans'")
        cur.execute("DELETE FROM django_migrations WHERE app = 'scans'")


class Migration(migrations.Migration):

    dependencies = [
        ('tracker', '0014_supplier_details'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [migrations.RunPython(drop_scans, migrations.RunPython.noop)]
