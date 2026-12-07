"""
WSGI config for inkpro project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/2.2/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'inkpro.settings')

application = get_wsgi_application()

# Apply new migrations even when App Service starts gunicorn directly instead
# of through startup.sh. See main/boot.py.
from main.boot import migrate_on_boot  # noqa: E402

migrate_on_boot()

# Send the weekly report on hosts with no Celery beat. See main/scheduler.py.
from main.scheduler import start_scheduler  # noqa: E402

start_scheduler()
