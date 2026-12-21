"""Private uploads, served only to the people entitled to them.

Customers' artwork and the generated quote documents live under MEDIA_ROOT
like the product photos, but they are not public: a quote PDF names the
customer, their contact details and their prices, and is filed under its
quote number, which anyone could count through. MediaFilesMiddleware serves
only the public photo folders; requests for anything else under ``/media/``
arrive here.

* Staff may open any private file (the staff portal and the admin link to
  them by their ordinary ``/media/`` address, so those links keep working).
* A customer reaches their own quote document through the quote's secret
  link (``/q/<token>/pdf/``), the same token that already shows them the quote.

Files are always sent as downloads with ``nosniff``, never displayed inline:
an uploaded "artwork" file could be an HTML or SVG page, and opened inline on
this domain it would run its script with the viewer's session.
"""

import mimetypes
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404

from .models import Quote
from .permissions import staff_required

#: Media folders that are private (staff, or the customer via their token).
PRIVATE_MEDIA_PREFIXES = ('quotes/', 'artwork/')


def _private_path(relative):
    """The absolute path of *relative* inside MEDIA_ROOT, or Http404.

    Refuses anything outside the private folders, and anything that resolves
    outside MEDIA_ROOT (``..``, absolute paths, symlinks out).
    """
    if not relative or not relative.startswith(PRIVATE_MEDIA_PREFIXES):
        raise Http404
    root = Path(settings.MEDIA_ROOT).resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise Http404 from None
    if not path.is_file():
        raise Http404
    return path


def _download(path):
    content_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    # Never let the browser render an uploaded page or script as this site.
    if content_type in ('text/html', 'image/svg+xml', 'application/xhtml+xml', 'text/xml'):
        content_type = 'application/octet-stream'
    response = FileResponse(path.open('rb'), as_attachment=True, filename=path.name,
                            content_type=content_type)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


def private_media(request, path):
    """Any private upload, for staff (portal and admin links). A path outside
    the private folders (a missing public photo, say) is a plain 404."""
    if not path.startswith(PRIVATE_MEDIA_PREFIXES):
        raise Http404
    return _staff_download(request, path)


@staff_required
def _staff_download(request, path):
    return _download(_private_path(path))


def public_quote_pdf(request, token):
    """The customer's copy of their quote document, by the quote's secret link."""
    quote = Quote.objects.filter(access_token=token).first()
    if quote is None or quote.status not in Quote.CUSTOMER_VISIBLE or not quote.pdf_file:
        raise Http404
    return _download(_private_path(quote.pdf_file.name))
