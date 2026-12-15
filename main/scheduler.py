"""A small in-process scheduler for the scheduled reports.

App Service runs gunicorn and nothing else: there is no Celery beat and no
cron. ``start_scheduler`` (called from ``inkpro.wsgi``) starts a daemon thread
in each web worker that checks every few minutes whether a report is due by
the schedule set in the admin. ``send_report_if_due`` claims the period in the
database before it sends, so several workers checking at once send one email.

The thread only runs while the app does. On a plan that unloads idle sites,
switch on *Always On* (App Service > Configuration > General settings), or a
quiet morning delays the report until the next visit.
"""

import logging
import os
import random
import threading
import time

from django.conf import settings

logger = logging.getLogger(__name__)

#: Seconds between checks. Each check is one small query when nothing is due.
CHECK_INTERVAL = 5 * 60

_started = False
_lock = threading.Lock()


def scheduler_enabled(environ=None) -> bool:
    """On App Service without a Celery broker, or wherever the setting says so."""
    environ = os.environ if environ is None else environ
    setting = str(settings.WEEKLY_REPORT_SCHEDULER).strip().lower()
    if setting in ('1', 'true', 'yes', 'on'):
        return True
    if setting in ('0', 'false', 'no', 'off'):
        return False
    return bool(environ.get('WEBSITE_SITE_NAME')) and not settings.CELERY_BROKER_URL


def check_once():
    """One scheduler tick: send whatever is due, never raise."""
    from django.db import close_old_connections

    from .weekly_report import send_report_if_due
    from .weekly_summary import send_summary_if_due

    close_old_connections()
    try:
        for send_if_due in (send_report_if_due, send_summary_if_due):
            try:
                send_if_due()
            except Exception:
                logger.exception('Report schedule check failed (%s).', send_if_due.__name__)
    finally:
        close_old_connections()


def _run():
    # Stagger the workers, and let the site finish booting first.
    time.sleep(random.uniform(60, 180))
    while True:
        check_once()
        time.sleep(CHECK_INTERVAL + random.uniform(0, 30))


def start_scheduler(environ=None) -> bool:
    """Start the background thread once per process. Returns True if started."""
    global _started
    if not scheduler_enabled(environ):
        return False
    with _lock:
        if _started:
            return False
        _started = True
    threading.Thread(target=_run, name='weekly-report-scheduler', daemon=True).start()
    logger.info('Report scheduler started.')
    return True
