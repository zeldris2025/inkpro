import datetime

import django.utils.timezone
from django.db import migrations, models

import main.models


def fill_period_end(apps, schema_editor):
    """Reports logged so far were all weekly."""
    WeeklyReport = apps.get_model('main', 'WeeklyReport')
    for row in WeeklyReport.objects.order_by('pk'):
        row.period_end = row.period_start + datetime.timedelta(days=7)
        row.save(update_fields=['period_end'])


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0016_weekly_report'),
    ]

    operations = [
        migrations.CreateModel(
            name='ReportSchedule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('is_enabled', models.BooleanField(default=True, help_text='Untick to stop sending the report. Recipients are kept.', verbose_name='send the report')),
                ('repeat', models.CharField(choices=[('DAILY', 'Every day'), ('WEEKLY', 'Every week'), ('FORTNIGHTLY', 'Every two weeks'), ('MONTHLY', 'Every month')], default='WEEKLY', max_length=20)),
                ('start_date', models.DateField(default=main.models._next_monday, help_text='The first send. Later sends follow from it: a weekly report started on a Monday goes every Monday; a monthly one started on the 1st goes on the 1st.')),
                ('send_time', models.TimeField(default=datetime.time(7, 0), help_text='Apia time.')),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'report schedule',
                'verbose_name_plural': 'report schedule',
            },
        ),
        migrations.RenameField(
            model_name='weeklyreport',
            old_name='week_start',
            new_name='period_start',
        ),
        migrations.AlterField(
            model_name='weeklyreport',
            name='period_start',
            field=models.DateField(help_text='First day the report covers.'),
        ),
        migrations.AddField(
            model_name='weeklyreport',
            name='period_end',
            field=models.DateField(default=django.utils.timezone.localdate, help_text='Day after the last day the report covers.'),
            preserve_default=False,
        ),
        migrations.RunPython(fill_period_end, migrations.RunPython.noop),
        migrations.AlterModelOptions(
            name='weeklyreport',
            options={'ordering': ['-period_start'], 'verbose_name': 'report sent', 'verbose_name_plural': 'report history'},
        ),
        migrations.AlterField(
            model_name='emailtemplate',
            name='key',
            field=models.CharField(choices=[('QUOTE_RECEIVED', 'Customer — quote request received'), ('QUOTE_SENT', 'Customer — your quote is ready'), ('QUOTE_ACCEPTED', 'Customer — final quote after accepting'), ('STAFF_NEW_QUOTE', 'Staff — new quote request'), ('STAFF_QUOTE_RESPONSE', 'Staff — customer accepted or declined'), ('MANAGER_APPROVAL_REQUEST', 'Manager — quote waiting for approval'), ('STAFF_QUOTE_APPROVED', 'Staff — your quote was approved'), ('PAYMENT_REMINDER', 'Customer — payment reminder'), ('STAFF_OVERDUE_DIGEST', 'Staff — daily overdue invoices summary'), ('WEEKLY_REPORT', 'Managers — scheduled report')], max_length=40, unique=True),
        ),
        migrations.AddConstraint(
            model_name='weeklyreport',
            constraint=models.UniqueConstraint(fields=('period_start', 'period_end'), name='one_report_per_period'),
        ),
    ]
