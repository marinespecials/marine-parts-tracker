"""Import Βιβλίο εσόδων/εξόδων Excel files, e.g. the 13 years of history:

    python manage.py import_books "C:\\...\\Φάκελος εταιριών" --dry-run
    python manage.py import_books "C:\\...\\Φάκελος εταιριών"

A folder is searched for files whose name starts with 'Έσοδα_Έξοδα', and for the SoftOne client and supplier
lists ('… Πελάτες.xlsx', '… Προμηθευτές.xlsx'). Already imported rows are skipped. A file whose totals don't match
its 'Γενικά σύνολα' row is not imported. Every book line is then put on a client or supplier card.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from books.importer import apply_files, plan_files
from books.parser import BookFileError, norm


class Command(BaseCommand):
    help = 'Import Βιβλίο εσόδων/εξόδων Excel exports (a file or a folder).'

    def add_arguments(self, parser):
        parser.add_argument('paths', nargs='+')
        parser.add_argument('--dry-run', action='store_true', help='Read and check only; save nothing.')

    def handle(self, *args, paths=(), dry_run=False, **opts):
        files = []
        for p in map(Path, paths):
            if p.is_dir():
                files += sorted(f for f in p.rglob('*.xlsx') if norm(f.name).startswith('ΕΣΟΔΑ_ΕΞΟΔΑ')
                                or norm(f.stem).endswith(('ΠΕΛΑΤΕΣ', 'ΠΡΟΜΗΘΕΥΤΕΣ')))
            elif p.is_file():
                files.append(p)
            else:
                raise CommandError(f'Not found: {p}')
        if not files:
            raise CommandError('No Έσοδα_Έξοδα*.xlsx files found.')

        plan = plan_files([(f, f.name) for f in files])
        problems = len(plan['errors'])
        for e in plan['errors']:
            self.stdout.write(self.style.ERROR(f'✗ {e}'))
        for p in plan['books']:
            h = p['header']
            line = (f"{p['filename']}: {h['owner_name']} {h['year']} · {p['n_rows']} rows "
                    f"({p['n_new']} new, {p['n_existing']} already in) · "
                    f"income {p['income']:.2f} · expenses {p['expenses']:.2f}")
            if p['failed_checks']:
                problems += 1
                self.stdout.write(self.style.ERROR('✗ ' + line))
                for c in p['failed_checks']:
                    self.stdout.write(f"    {c['column']}: book says {c['expected']}, read {c['read']}")
            else:
                self.stdout.write(self.style.SUCCESS('✓ ' + line))
        for p in plan['lists']:
            what = 'clients' if p['kind'] == 'IN' else 'suppliers'
            self.stdout.write(self.style.SUCCESS(
                f"✓ {what} lists: {p['n_rows']} rows · {len(p['new'])} new cards · {len(p['update'])} already in"))
        if dry_run:
            result = 'dry run, nothing saved'
        else:
            r = apply_files(plan)
            result = (f"{r['entries']} entries added · {r['cards_new']} new cards · {r['cards_updated']} filled in · "
                      f"{r['linked']} lines put on a card")
        self.stdout.write(f'\n{len(files)} files · {problems} with problems · {result}')
