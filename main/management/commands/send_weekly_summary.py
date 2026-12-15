"""Send, preview or save the Monday-to-Saturday weekly report.

The app sends it by itself on the day and time set in the admin (Weekly
report schedule); this command is for checking it and for hosts that use cron::

    python manage.py send_weekly_summary                      # send it if due (safe to repeat)
    python manage.py send_weekly_summary --now                # the latest week, to the recipients, now
    python manage.py send_weekly_summary --to you@example.com # ...to someone else instead
    python manage.py send_weekly_summary --save .             # write the PDF and PNG here, send nothing
    python manage.py send_weekly_summary --ago 1 --save .     # the week before the latest one
"""

import pathlib
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from main.models import WeeklySummarySchedule
from main.weekly_report import period_label
from main.weekly_summary import (
    active_recipients,
    build_summary,
    latest_week_start,
    render,
    send_summary,
    send_summary_if_due,
)


class Command(BaseCommand):
    help = 'Send the Monday-to-Saturday weekly report if it is due, or preview it now.'

    def add_arguments(self, parser):
        parser.add_argument('--now', action='store_true',
                            help='Send straight away, whether or not it went out already.')
        parser.add_argument('--to', action='append', default=[], metavar='EMAIL',
                            help='Send to this address instead of the recipients. Repeatable.')
        parser.add_argument('--ago', type=int, default=0, metavar='N',
                            help='Report on the week N weeks before the latest one. Default: 0.')
        parser.add_argument('--save', metavar='DIR',
                            help='Write the PDF and PNG to this folder instead of emailing.')

    def handle(self, *args, **options):
        schedule = WeeklySummarySchedule.load()
        week_start = latest_week_start(schedule) - timedelta(weeks=options['ago'])
        label = period_label(*schedule.week_for(week_start))

        if options['save']:
            folder = pathlib.Path(options['save'])
            folder.mkdir(parents=True, exist_ok=True)
            summary = build_summary(week_start)
            pdf, png = render(summary)
            for suffix, content in (('pdf', pdf), ('png', png)):
                path = folder / f'{summary.filename_stem}.{suffix}'
                path.write_bytes(content)
                self.stdout.write(f'Wrote {path}')
            return

        if options['now'] or options['to'] or options['ago']:
            recipients = options['to'] or active_recipients()
            if not recipients:
                raise CommandError('No active weekly report recipients. Add some in the admin, or pass --to.')
            send_summary(week_start, recipients)
            self.stdout.write(self.style.SUCCESS(f'Sent the weekly report for {label} to {", ".join(recipients)}.'))
            return

        self.stdout.write(f'Schedule: {schedule}.')
        row = send_summary_if_due()
        if row:
            self.stdout.write(self.style.SUCCESS(f'Sent the weekly report for {row}.'))
            return
        next_send = schedule.next_send()
        self.stdout.write('Nothing to send now' + (
            f'; the next weekly report goes out {next_send:%d %b %Y %H:%M}.' if next_send else ': the schedule is off.'
        ))
