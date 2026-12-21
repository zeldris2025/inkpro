"""Serve user media in production.

Django only wires ``MEDIA_URL`` into the URLconf when ``DEBUG`` is on, and
WhiteNoise deliberately handles static files only. That leaves every uploaded
file — the product photography, customer artwork and generated quote PDFs —
returning 404 the moment the site is deployed.

This middleware is WhiteNoise re-pointed at ``MEDIA_ROOT``. It inherits the
parent's conditional-request, range-request and compression handling rather
than reimplementing it, then swaps the prefix and file list over to media.

``autorefresh`` is forced on because the media directory changes while the
process is running: a customer uploading artwork must not have to wait for a
restart to see it. That costs one stat() per media request, which is the right
trade at this traffic level.

When a remote store such as Azure Blob Storage is configured the store serves
media directly, and this middleware finds nothing and stands aside.

Only the public folders are served here: the product photography
(``PUBLIC_MEDIA_PREFIXES``). Customers' artwork and the quote documents are
private — a quote PDF carries a customer's name, contact details and prices,
and its file name is the guessable quote number — so those fall through to
``main.views_files``, which checks who is asking first.
"""

from django.conf import settings as django_settings
from django.http import HttpResponse
from whitenoise.middleware import WhiteNoiseMiddleware

#: Media folders anyone may fetch: the service and gallery photography.
PUBLIC_MEDIA_PREFIXES = ('categories/', 'services/')


class PlatformProbeMiddleware:
    """Answer App Service's own probes before anything else sees them.

    App Service's health check and container warm-up ping reach the app on its
    internal address, over plain HTTP. With ALLOWED_HOSTS limited to the real
    domain and HTTPS enforced, both would otherwise get a 400 or a redirect and
    the platform would decide the site is down. ``/health/`` reveals nothing
    about who is asking, so answering it here is safe.
    """

    WARMUP_PATHS = ('/robots933456.txt',)

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info in self.WARMUP_PATHS:
            return HttpResponse('', content_type='text/plain')
        if request.path_info == '/health/':
            from .views import health_check

            return health_check(request)
        return self.get_response(request)


class MediaFilesMiddleware(WhiteNoiseMiddleware):
    def __init__(self, get_response=None, settings=django_settings):
        # Let the parent wire up everything it needs, then take it off the
        # static files and put it on media. Building the WhiteNoise base class
        # directly instead leaves attributes such as `use_finders` unset.
        super().__init__(get_response, settings)

        self.use_finders = False
        self.autorefresh = True
        self.files = {}
        self.directories = []
        self.static_prefix = settings.MEDIA_URL

        root = getattr(settings, 'MEDIA_ROOT', None)
        if root:
            self.add_files(str(root), prefix=settings.MEDIA_URL)

    def find_file(self, url):
        """Serve a media file only from a public folder; anything else falls
        through to the access-checked view (main.views_files)."""
        relative = url[len(self.static_prefix):] if url.startswith(self.static_prefix) else ''
        if not relative.startswith(PUBLIC_MEDIA_PREFIXES) or '..' in relative:
            return None
        return super().find_file(url)
