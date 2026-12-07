"""Send, preview or save the scheduled management report.

The app sends it by itself on the schedule set in the admin (Report
schedule); this command is for checking it and for hosts that use cron::

    python manage.py send_weekly_report                      # send it if due (safe to repeat)
    python manage.py send_weekly_report --now                # the latest report, to the recipients, now
    python manage.py send_weekly_report --to you@example.com # ...to someone else instead
    python manage.py send_weekly_report --save .             # write the PDF and PNG here, send nothing
    python manage.py send_weekly_report --ago 1 --save .     # the report before the latest one
"""

import pathlib

from django.core.management.base import BaseCommand, CommandError

from main.models import ReportSchedule
from main.weekly_report import (
    active_recipients,
    build_report,
    period_label,
    render,
    send_report,
    send_report_if_due,
)


class Command(BaseCommand):
    help = 'Send the scheduled report if it is due, or preview it now.'

    def add_arguments(self, parser):
        parser.add_argument('--now', action='store_true',
                            help='Send straight away, whether or not it went out already.')
        parser.add_argument('--to', action='append', default=[], metavar='EMAIL',
                            help='Send to this address instead of the report recipients. Repeatable.')
        parser.add_argument('--ago', type=int, default=0, metavar='N',
                            help='Report on the period N sends before the latest one. Default: 0.')
        parser.add_argument('--save', metavar='DIR',
                            help='Write the PDF and PNG to this folder instead of emailing.')

    def handle(self, *args, **options):
        schedule = ReportSchedule.load()
        index = schedule.latest_index() - options['ago']
        label = period_label(*schedule.period(index))

        if options['save']:
            folder = pathlib.Path(options['save'])
            folder.mkdir(parents=True, exist_ok=True)
            report = build_report(schedule, index)
            pdf, png = render(report)
            for suffix, content in (('pdf', pdf), ('png', png)):
                path = folder / f'{report.filename_stem}.{suffix}'
                path.write_bytes(content)
                self.stdout.write(f'Wrote {path}')
            return

        if options['now'] or options['to'] or options['ago']:
            recipients = options['to'] or active_recipients()
            if not recipients:
                raise CommandError('No active report recipients. Add some in the admin, or pass --to.')
            send_report(schedule, index, recipients)
            self.stdout.write(self.style.SUCCESS(f'Sent the report for {label} to {", ".join(recipients)}.'))
            return

        self.stdout.write(f'Schedule: {schedule}.')
        row = send_report_if_due()
        if row:
            self.stdout.write(self.style.SUCCESS(f'Sent the report for {row}.'))
            return
        next_send = schedule.next_send()
        self.stdout.write('Nothing to send now' + (
            f'; the next report goes out {next_send:%d %b %Y %H:%M}.' if next_send else ': the schedule is off.'
        ))
