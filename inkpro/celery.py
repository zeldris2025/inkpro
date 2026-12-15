"""Celery application.

Only used when ``CELERY_BROKER_URL`` is set; otherwise ``main.tasks`` runs work
inline. Start a worker with::

    celery -A inkpro worker -l info
    celery -A inkpro beat -l info      # payment reminders and the weekly report
"""

import os

from celery import Celery
from celery.schedules import crontab

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'inkpro.settings')

app = Celery('inkpro')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()

app.conf.beat_schedule = {
    'send-payment-reminders': {
        'task': 'main.send_payment_reminders_task',
        # Weekday mornings, so reminders land during business hours.
        'schedule': crontab(hour=9, minute=0, day_of_week='mon-fri'),
    },
    'send-weekly-report': {
        'task': 'main.send_weekly_report_task',
        # Every five minutes; the task reads the schedule set in the admin and
        # sends each report once.
        'schedule': crontab(minute='*/5'),
    },
    'send-weekly-summary': {
        'task': 'main.send_weekly_summary_task',
        # Likewise for the Monday-to-Saturday weekly report.
        'schedule': crontab(minute='*/5'),
    },
}
