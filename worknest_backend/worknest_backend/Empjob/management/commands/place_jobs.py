from django.core.management.base import BaseCommand
from django.db.models import Q

from Empjob.models import Jobs


class Command(BaseCommand):
    help = 'Give older jobs a map position from their location text, so that they can be found by distance.'

    def handle(self, *args, **options):
        unknown = []
        for job in Jobs.objects.filter(Q(latitude=None) | Q(longitude=None)).select_related('employer__user'):
            job.save()
            if job.latitude is None:
                unknown.append(job.location or 'no location')
        placed = Jobs.objects.exclude(latitude=None).count()
        self.stdout.write(f'{placed} of {Jobs.objects.count()} jobs have a map position.')
        if unknown:
            self.stdout.write('Not found on the map: ' + '; '.join(sorted(set(unknown))))
