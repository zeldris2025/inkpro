"""What a customer may upload as artwork.

Only print artwork and reference images, and only up to
``settings.MAX_ARTWORK_UPLOAD_BYTES``. Anything else (a web page, a script, an
executable, a file big enough to fill the disk) is refused before it is saved.
Accepted files are still only ever served to staff, as downloads
(main/views_files.py).
"""

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError

#: The formats the quote form tells customers it takes, plus common variants.
ARTWORK_EXTENSIONS = {
    '.pdf', '.ai', '.eps', '.png', '.jpg', '.jpeg', '.tif', '.tiff', '.psd', '.webp', '.heic',
}


def validate_artwork(upload):
    """Raise ValidationError unless *upload* is an acceptable artwork file."""
    if not upload:
        return
    extension = Path(upload.name or '').suffix.lower()
    if extension not in ARTWORK_EXTENSIONS:
        raise ValidationError(
            'Please upload PDF, AI, EPS, PNG, JPG, TIFF, PSD, WebP or HEIC artwork.'
        )
    limit = settings.MAX_ARTWORK_UPLOAD_BYTES
    if upload.size and upload.size > limit:
        raise ValidationError(
            f'That file is over {limit // (1024 * 1024)} MB. Please send a smaller copy, '
            'or skip it and we will collect the artwork when we follow up.'
        )
