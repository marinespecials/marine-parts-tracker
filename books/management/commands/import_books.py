"""Import Βιβλίο εσόδων/εξόδων Excel files, e.g. the 13 years of history:

    python manage.py import_books "C:\\...\\Φάκελος εταιριών" --dry-run
    python manage.py import_books "C:\\...\\Φάκελος εταιριών"

A folder is searched for files whose name starts with 'Έσοδα_Έξοδα'. Already imported rows are skipped.
A file whose totals don't match its 'Γενικά σύνολα' row is not imported.
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from books.importer import apply_plan, plan_file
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
                files += sorted(f for f in p.rglob('*.xlsx') if norm(f.name).startswith('ΕΣΟΔΑ_ΕΞΟΔΑ'))
            elif p.is_file():
                files.append(p)
            else:
                raise CommandError(f'Not found: {p}')
        if not files:
            raise CommandError('No Έσοδα_Έξοδα*.xlsx files found.')

        total_new = problems = 0
        for f in files:
            try:
                plan = plan_file(f, f.name)
            except BookFileError as e:
                problems += 1
                self.stdout.write(self.style.ERROR(f'✗ {f.name}: {e}'))
                continue
            h = plan['header']
            line = (f"{f.name}: {h['owner_name']} {h['year']} · {plan['n_rows']} rows "
                    f"({plan['n_new']} new, {plan['n_existing']} already in) · "
                    f"income {plan['income']:.2f} · expenses {plan['expenses']:.2f}")
            if plan['failed_checks']:
                problems += 1
                self.stdout.write(self.style.ERROR('✗ ' + line))
                for c in plan['failed_checks']:
                    self.stdout.write(f"    {c['column']}: book says {c['expected']}, read {c['read']}")
                continue
            if not dry_run:
                plan_new = apply_plan(plan)
                total_new += plan_new
            self.stdout.write(self.style.SUCCESS('✓ ' + line))
        result = 'dry run, nothing saved' if dry_run else f'{total_new} entries added'
        self.stdout.write(f'\n{len(files)} files · {problems} with problems · {result}')
