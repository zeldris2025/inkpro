"""The homepage service showcase: which 3D scene each service gets, and the
choices a visitor can make in it.

Keyed by ``ServiceCategory.slug``. A service with no entry here still appears
in the showcase, on the generic ``card`` scene (its photo on a floating card)
with no choices. Each option is one of:

``swatch``  colour chips; ``value`` is a CSS hex colour the scene applies.
``choice``  pill buttons; ``value`` is a key the scene understands.
``text``    a short free-text field (``max`` characters), e.g. a name.

Whatever the visitor picks is written into the quote builder's brief when they
follow "Quote this", as "Tee colour: Navy; Print size: A4", so the choice
reaches the team with the request.
"""

import json

from django.urls import reverse
from django.utils.html import json_script
from django.utils.safestring import mark_safe


def _unbraced(text):
    """JSON with no ``}}`` in it.

    Nested objects close with ``}}``, which reads as leftover template syntax
    (TemplateHygieneTests looks for exactly that in rendered pages). A space
    between the braces is still the same JSON.
    """
    return text.replace('}}', '} }')

TEE_COLOURS = [
    ('White', '#f2f2ee'),
    ('Black', '#161616'),
    ('Navy', '#1b2a4a'),
    ('Royal blue', '#1f4fbf'),
    ('Red', '#c8102e'),
    ('Ink yellow', '#ffd200'),
    ('Heather grey', '#8e8e8e'),
    ('Forest green', '#1e4d2b'),
]
BRIGHT_COLOURS = [
    ('Ink yellow', '#ffd200'),
    ('Cyan', '#00aeef'),
    ('Magenta', '#ec008c'),
    ('Black', '#161616'),
    ('White', '#f2f2ee'),
    ('Red', '#c8102e'),
]
PAINT_COLOURS = [
    ('Ink yellow', '#ffcc00'),
    ('Racing red', '#b3001b'),
    ('Ocean blue', '#0a4f9e'),
    ('Arctic white', '#e9ecef'),
    ('Jet black', '#0b0b0c'),
    ('Graphite', '#3a3d42'),
    ('Magenta', '#c2006f'),
    ('Lime', '#7ac70c'),
]


def swatch(key, label, colours, default=0):
    return {
        'key': key,
        'label': label,
        'type': 'swatch',
        'choices': [{'label': name, 'value': value} for name, value in colours],
        'default': colours[default][1],
    }


def choice(key, label, choices, default=0):
    return {
        'key': key,
        'label': label,
        'type': 'choice',
        'choices': [{'label': name, 'value': value} for name, value in choices],
        'default': choices[default][1],
    }


def text(key, label, default, max_length):
    return {'key': key, 'label': label, 'type': 'text', 'default': default, 'max': max_length}


SHOWCASE = {
    'heat-press': {
        'scene': 'tees',
        'hint': 'Tap a tee on the rail, or pick a colour.',
        'options': [
            swatch('colour', 'Tee colour', TEE_COLOURS, default=1),
            choice('size', 'Print size', [('A5', 'a5'), ('A4', 'a4'), ('A3', 'a3')], default=1),
        ],
    },
    'names-numbers': {
        'scene': 'jersey',
        'hint': 'Type a name and number and watch them print.',
        'options': [
            text('name', 'Name', 'TUILAGI', 12),
            text('number', 'Number', '10', 2),
            swatch('colour', 'Kit colour', TEE_COLOURS, default=3),
        ],
    },
    'banner-prints': {
        'scene': 'banner',
        'hint': 'Full colour, hemmed and eyeletted.',
        'options': [swatch('colour', 'Banner colour', BRIGHT_COLOURS)],
    },
    'sticker-prints': {
        'scene': 'sticker',
        'hint': 'Large-format stickers for walls, windows and displays.',
        'options': [
            swatch('colour', 'Sticker colour', BRIGHT_COLOURS, default=1),
            choice('finish', 'Finish', [('Gloss', 'gloss'), ('Matte', 'matte')]),
        ],
    },
    'small-format-stickers': {
        'scene': 'bottle',
        'hint': 'Labels for bottles, jars and packaging.',
        'options': [
            choice('container', 'Container', [('Bottle', 'bottle'), ('Jar', 'jar')]),
            swatch('colour', 'Label colour', BRIGHT_COLOURS, default=2),
        ],
    },
    'vehicle-decals': {
        'scene': 'car',
        'hint': 'Drag to turn the car. Pick a colour and a finish.',
        'options': [
            swatch('colour', 'Wrap colour', PAINT_COLOURS),
            choice('finish', 'Finish', [('Gloss', 'gloss'), ('Satin', 'satin'), ('Matte', 'matte')]),
            choice('logo', 'Door graphic', [('Logo', 'on'), ('None', 'off')]),
        ],
        'credit': 'Car model: “Car Concept” by Eric Chadwick / Darmstadt Graphics Group, CC BY 4.0',
    },
    'one-way-vision': {
        'scene': 'window',
        'hint': 'A full graphic outside, a clear view from inside.',
        'options': [choice('view', 'View from', [('Outside', 'outside'), ('Inside', 'inside')])],
    },
    'canvas-prints': {
        'scene': 'canvas',
        'hint': 'Gallery-wrapped over a timber frame.',
        'options': [
            choice('size', 'Size', [('A3', 'a3'), ('A2', 'a2'), ('A1', 'a1'), ('A0', 'a0')], default=1),
        ],
    },
    'pull-up-banners': {
        'scene': 'pullup',
        'hint': 'Up in seconds, packed away in a carry bag.',
        'options': [swatch('colour', 'Banner colour', BRIGHT_COLOURS, default=3)],
    },
    'funeral-badges': {
        'scene': 'badge',
        'hint': 'Printed and finished the same day where needed.',
        'options': [
            choice('size', 'Size', [('Medium', 'medium'), ('Large', 'large')]),
            swatch('colour', 'Border colour', [
                ('Black', '#161616'), ('Purple', '#5b2a86'), ('Navy', '#1b2a4a'),
                ('Gold', '#c9a227'), ('White', '#f2f2ee'),
            ]),
        ],
    },
}
DEFAULT = {'scene': 'card', 'hint': '', 'options': []}


def showcase_items(categories):
    """Pair each category with its scene and options, ready for the template.

    ``state`` is the Alpine component's starting data, JSON-encoded; the
    template drops it into an attribute, where Django's autoescaping keeps it
    safe and the browser decodes it back before Alpine reads it.
    """
    items = []
    for category in categories:
        spec = SHOWCASE.get(category.slug, DEFAULT)
        image = category.card_image
        items.append({
            'category': category,
            'scene': spec['scene'],
            'hint': spec['hint'],
            'options': spec['options'],
            'credit': spec.get('credit', ''),
            'image_url': image.url if image else '',
            'state': _unbraced(json.dumps({
                'slug': category.slug,
                'picks': {o['key']: o['default'] for o in spec['options']},
                'labels': {
                    o['key']: next(
                        (c['label'] for c in o.get('choices', []) if c['value'] == o['default']),
                        o['default'],
                    )
                    for o in spec['options']
                },
                'names': {o['key']: o['label'] for o in spec['options']},
            })),
        })
    return items


def stage_config(items, logo_url, car_url):
    """What the 3D stage needs to know, as one JSON-serialisable dict."""
    return {
        'logo': logo_url,
        'car': car_url,
        'services': [
            {
                'slug': item['category'].slug,
                'name': item['category'].name,
                'scene': item['scene'],
                'image': item['image_url'],
                'picks': {o['key']: o['default'] for o in item['options']},
                'choices': {o['key']: o.get('choices', []) for o in item['options']},
            }
            for item in items
        ],
    }


def stage_config_script(*args, **kwargs):
    """``stage_config`` as a ``<script type="application/json">`` tag."""
    return mark_safe(_unbraced(json_script(stage_config(*args, **kwargs), 'showcase-config')))


#: The model the 3D showroom hero shows for each service. A service not listed
#: here gets ``print``: a poster with its name on it, so a new service still
#: has a place in the hero the day it is added.
HERO_MODELS = {
    'heat-press': 'tee',
    'names-numbers': 'jersey',
    'banner-prints': 'banner',
    'sticker-prints': 'stickers',
    'small-format-stickers': 'sheet',
    'vehicle-decals': 'van',
    'one-way-vision': 'window',
    'canvas-prints': 'canvas',
    'pull-up-banners': 'pullup',
    'funeral-badges': 'badge',
}


def price_line(category):
    """"From $5.00", as the service cards print it, or "Priced on quote"."""
    price = category.price_from
    return 'Priced on quote' if price is None else f'From ${price:,.2f}'


def hero_items(categories):
    """One entry per active service, in the rate card's order, for the hero.

    The hero turns through these: its model, the service's name and price as
    the cards below show them, a link to its card and one to its quote.
    """
    return [
        {
            'slug': category.slug,
            'model': HERO_MODELS.get(category.slug, 'print'),
            'name': category.name,
            'price': price_line(category),
            'card': f'#service-{category.slug}',
            'quote': reverse('quote_configure', args=[category.slug]),
        }
        for category in categories
    ]


def hero_items_script(items):
    """``hero_items`` as a ``<script type="application/json">`` tag."""
    return mark_safe(_unbraced(json_script(items, 'hero-items')))
