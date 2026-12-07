"""A small in-process scheduler for the weekly report.

App Service runs gunicorn and nothing else: there is no Celery beat and no
cron. ``start_scheduler`` (called from ``inkpro.wsgi``) starts a daemon thread
in each web worker that checks every few minutes whether a weekly report is
due. ``send_weekly_report_if_due`` claims the week in the database before it
sends, so several workers checking at once still send one email.

The thread only runs while the app does. On a plan that unloads idle sites,
switch on *Always On* (App Service > Configuration > General settings), or a
quiet Monday morning delays the report until the next visit.
"""

import logging
import os
import random
import threading
import time

from django.conf import settings

logger = logging.getLogger(__name__)

#: Seconds between checks. Each check is one small query when nothing is due.
CHECK_INTERVAL = 10 * 60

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

    from .weekly_report import send_weekly_report_if_due

    close_old_connections()
    try:
        send_weekly_report_if_due()
    except Exception:
        logger.exception('Weekly report check failed.')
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
    logger.info('Weekly report scheduler started.')
    return True
