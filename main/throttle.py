"""Simple rate limits, kept in Django's cache.

Stops password guessing at the sign-in forms (the site's and the admin's) and
stops the public forms being used to flood the office or customers' inboxes:
the contact form, sign-up, password reset and quote submission.

Counts live in the default cache. With the default local-memory cache each
gunicorn worker counts on its own, so the effective limit is the configured
one times the number of workers: still far below what guessing a password or
flooding an inbox needs. A shared cache (Redis) makes the limits exact.
"""

import hashlib

from django.core.cache import cache


def client_address(request):
    """The visitor's IP address.

    Behind App Service the connection comes from Azure's front end, which
    appends the real client to X-Forwarded-For. Only that last entry is
    trusted: anything before it was sent by the client and could be invented.
    """
    if request is None:
        return 'unknown'
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        last = forwarded.split(',')[-1].strip()
        # Azure writes "ip:port" for IPv4; an IPv6 address has several colons.
        if last.count(':') == 1:
            last = last.split(':')[0]
        if last:
            return last
    return request.META.get('REMOTE_ADDR', 'unknown')


def _key(scope, subject):
    digest = hashlib.sha256(str(subject).lower().encode('utf-8')).hexdigest()[:32]
    return f'throttle:{scope}:{digest}'


def count(scope, subject):
    return cache.get(_key(scope, subject), 0)


def hit(scope, subject, window):
    """Record one event for *subject*; returns the new count in the window."""
    key = _key(scope, subject)
    if cache.add(key, 1, window):
        return 1
    try:
        return cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, window)
        return 1


def reset(scope, subject):
    cache.delete(_key(scope, subject))


def over_limit(request, scope, limit, window):
    """Count this request against *scope* for the visitor's address and say
    whether it is over *limit* in *window* seconds."""
    return hit(scope, client_address(request), window) > limit
