"""Automatic sign-out: the server's half (static/js/session.js is the browser's).

A signed-in session ends after ``SESSION_IDLE_TIMEOUT`` seconds without a
request, and its cookie goes when the browser closes. Visitors who are not
signed in are left alone: their session holds the quote they are building.

The time of the last request lives in a signed cookie of its own rather than
in the session. Saving the session on every request would let two requests at
once overwrite each other's changes, and lose a draft quote.
"""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.core import signing
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

ACTIVE_COOKIE = 'ink_active'
#: Marks a session these rules apply to, so that deleting the cookie above
#: ends the session instead of starting its clock again.
GUARDED = 'idle_guard'

SIGNED_OUT = {
    'idle': 'You were signed out because there was no activity for a while. Please sign in again.',
    'closed': 'You were signed out because InkPro was closed. Please sign in again.',
}


def _signer():
    return signing.TimestampSigner(salt='main.sessions')


def is_idle(request):
    """Whether this signed-in request comes too long after the one before it."""
    if GUARDED not in request.session:
        return False  # signed in before these rules, or this very moment
    try:
        owner = _signer().unsign(
            request.COOKIES.get(ACTIVE_COOKIE, ''), max_age=settings.SESSION_IDLE_TIMEOUT
        )
    except signing.BadSignature:  # missing, tampered with or too old
        return True
    return owner != str(request.user.pk)


class IdleSignOutMiddleware:
    """Signs out a session left idle, and restarts the clock on every request.

    Goes after the authentication and message middleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and is_idle(request):
            logout(request)
            messages.info(request, SIGNED_OUT['idle'])

        response = self.get_response(request)

        if request.user.is_authenticated:
            if GUARDED not in request.session:
                request.session[GUARDED] = True
                request.session.set_expiry(0)  # the cookie goes with the browser
            response.set_cookie(
                ACTIVE_COOKIE,
                _signer().sign(request.user.pk),
                httponly=True,
                secure=settings.SESSION_COOKIE_SECURE,
                samesite='Lax',
            )
        elif ACTIVE_COOKIE in request.COOKIES:
            response.delete_cookie(ACTIVE_COOKIE, samesite='Lax')
        return response


@never_cache
def session_ping(request):
    """The page saying someone is using it. The middleware does the work."""
    return JsonResponse({'signed_in': request.user.is_authenticated})


# Exempt because the page may be older than the current CSRF token. All it can
# do is sign someone out, and the session cookie is not sent cross-site anyway.
@csrf_exempt
@require_POST
def session_end(request):
    """Sign out and go back to the same page, which asks for a sign-in if it needs one."""
    if request.user.is_authenticated:
        logout(request)
        messages.info(request, SIGNED_OUT.get(request.POST.get('reason'), SIGNED_OUT['idle']))
    target = request.POST.get('next', '')
    if not target.startswith('/') or not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        target = 'home'
    return redirect(target)
