from django.core.management.base import BaseCommand

from Empjob.models import Jobs
from Empjob.search import rebuild


class Command(BaseCommand):
    help = 'Fill in the search words of every job again, for example after new names were added in Empjob/search.py.'

    def handle(self, *args, **options):
        rebuild(Jobs.objects.all())
        self.stdout.write(f'{Jobs.objects.count()} jobs are ready to be searched.')
