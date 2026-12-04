"""Work the app does for itself when the web server loads it.

``startup.sh`` migrates the database before gunicorn starts, but only when
App Service's Startup Command is set to run it. Without that setting App
Service starts gunicorn on ``inkpro.wsgi`` directly, and new migrations are
never applied. ``migrate_on_boot`` closes that gap: ``inkpro.wsgi`` calls it,
so every deploy migrates whichever way the app was started.
"""

import logging
import os

logger = logging.getLogger(__name__)

#: Arbitrary key for the PostgreSQL advisory lock that serialises migrations
#: across gunicorn workers, which all load the WSGI module at once.
MIGRATE_LOCK_ID = 74_726_150


def auto_migrate_enabled(environ=None) -> bool:
    """Migrate on boot on App Service, or wherever ``AUTO_MIGRATE`` says so.

    Off by default elsewhere, so ``runserver`` on a developer's machine never
    changes their database behind their back.
    """
    environ = os.environ if environ is None else environ
    setting = environ.get('AUTO_MIGRATE', '').strip().lower()
    if setting in ('1', 'true', 'yes', 'on'):
        return True
    if setting in ('0', 'false', 'no', 'off'):
        return False
    return bool(environ.get('WEBSITE_SITE_NAME'))  # set by Azure App Service


def pending_migrations(connection):
    from django.db.migrations.executor import MigrationExecutor

    executor = MigrationExecutor(connection)
    return executor.migration_plan(executor.loader.graph.leaf_nodes())


def migrate_on_boot(environ=None) -> None:
    """Apply any unapplied migrations; never stop the site from starting.

    A failure is logged and left for ``/health/`` to report, which is easier
    to diagnose than a container that will not boot.
    """
    if not auto_migrate_enabled(environ):
        return

    from django.core.management import call_command
    from django.db import connection

    try:
        locked = connection.vendor == 'postgresql'
        if locked:
            # Blocks until any other worker's migration has finished.
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_lock(%s)', [MIGRATE_LOCK_ID])
        try:
            if pending_migrations(connection):
                logger.warning('Applying pending migrations on boot.')
                call_command('migrate', interactive=False, verbosity=1)
        finally:
            if locked:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_unlock(%s)', [MIGRATE_LOCK_ID])
    except Exception:
        logger.exception('Migrating on boot failed; /health/ will report what is pending.')
    finally:
        # Hand each request a fresh connection rather than this boot-time one.
        connection.close()
