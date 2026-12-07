"""Send, preview or save the weekly report.

The app sends it by itself every Monday morning (see main/weekly_report.py);
this command is for checking it and for hosts that would rather use cron::

    python manage.py send_weekly_report                      # send it if due (safe to repeat)
    python manage.py send_weekly_report --now                # last week's report, to the recipients, now
    python manage.py send_weekly_report --to you@example.com # ...to someone else instead
    python manage.py send_weekly_report --save .             # write the PDF and PNG here, send nothing
    python manage.py send_weekly_report --week 2026-11-30 --save .
"""

import pathlib
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from main.weekly_report import (
    active_recipients,
    build_report,
    due_week,
    render,
    send_report,
    send_weekly_report_if_due,
)


class Command(BaseCommand):
    help = 'Send the weekly report if it is due, or preview it now.'

    def add_arguments(self, parser):
        parser.add_argument('--now', action='store_true',
                            help='Send straight away, whether or not it went out already.')
        parser.add_argument('--to', action='append', default=[], metavar='EMAIL',
                            help='Send to this address instead of the report recipients. Repeatable.')
        parser.add_argument('--week', metavar='YYYY-MM-DD',
                            help='First day of the week to report on. Default: the last full week.')
        parser.add_argument('--save', metavar='DIR',
                            help='Write the PDF and PNG to this folder instead of emailing.')

    def handle(self, *args, **options):
        try:
            week = date.fromisoformat(options['week']) if options['week'] else due_week()
        except ValueError as exc:
            raise CommandError(f'--week: {exc}') from exc

        if options['save']:
            folder = pathlib.Path(options['save'])
            folder.mkdir(parents=True, exist_ok=True)
            report = build_report(week)
            pdf, png = render(report)
            for suffix, content in (('pdf', pdf), ('png', png)):
                path = folder / f'{report.filename_stem}.{suffix}'
                path.write_bytes(content)
                self.stdout.write(f'Wrote {path}')
            return

        if options['now'] or options['to'] or options['week']:
            recipients = options['to'] or active_recipients()
            if not recipients:
                raise CommandError('No active report recipients. Add some in the admin, or pass --to.')
            send_report(week, recipients)
            self.stdout.write(self.style.SUCCESS(
                f'Sent the report for the week of {week:%d %b %Y} to {", ".join(recipients)}.'
            ))
            return

        if not active_recipients():
            raise CommandError('No active report recipients. Add some in the admin first.')
        row = send_weekly_report_if_due()
        if row:
            self.stdout.write(self.style.SUCCESS(f'Sent the report for the week of {row.week_start:%d %b %Y}.'))
        else:
            self.stdout.write(f'Nothing to send: the report for the week of {week:%d %b %Y} '
                              'has gone out, is being sent, or has failed too often (see the admin).')
