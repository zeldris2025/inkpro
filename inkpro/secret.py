"""A secret key that is never the one published in the repository.

``SECRET_KEY`` signs sessions, password-reset links and CSRF tokens. Anyone who
knows it can sign in as any user, admin included. The development default in
settings.py is in the repository for anyone to read, so it must never sign a
production request.

On Azure App Service, when no ``SECRET_KEY`` application setting is given, a
random key is made once and kept in ``/home/site`` (the persistent volume,
outside the tree a deployment replaces), so it survives restarts and deploys
and every worker reads the same one. An explicit ``SECRET_KEY`` always wins.
"""

import os
import secrets
from pathlib import Path

#: The published development key. Only ever acceptable off App Service.
DEV_SECRET_KEY = 'django-insecure-inkpro-dev-key-change-me'

#: Where the generated production key is kept: persistent, outside wwwroot.
AZURE_SECRET_KEY_FILE = Path('/home/site/.django_secret_key')


def persistent_secret_key(path=AZURE_SECRET_KEY_FILE):
    """Read the key stored at *path*, creating it on first use.

    Created with O_EXCL so that, when several workers boot at once, exactly
    one writes the key and the rest read the same one.
    """
    path = Path(path)
    try:
        key = path.read_text(encoding='utf-8').strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(64)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another worker won the race; use its key.
        return path.read_text(encoding='utf-8').strip()
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(key)
    return key


def resolve_secret_key(configured, on_app_service, path=AZURE_SECRET_KEY_FILE):
    """The key to sign with, given the configured value (may be empty)."""
    if configured and configured != DEV_SECRET_KEY:
        return configured
    if on_app_service:
        return persistent_secret_key(path)
    return configured or DEV_SECRET_KEY
