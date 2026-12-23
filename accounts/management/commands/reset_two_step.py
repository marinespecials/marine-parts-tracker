from django.core.management.base import BaseCommand, CommandError

from accounts.models import TwoFactor


class Command(BaseCommand):
    help = 'Turn off two-step sign-in for someone who lost the phone and the recovery codes.'

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, username, **options):
        if not TwoFactor.objects.filter(user__username=username).delete()[0]:
            raise CommandError(f'{username} does not have two-step sign-in.')
        self.stdout.write(f'Two-step sign-in is off for {username}.')
