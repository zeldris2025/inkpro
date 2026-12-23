"""The management report: a one-page summary, emailed on a schedule.

When it goes out is set in the admin under *Report schedule*: a first send
date, a time (Apia) and a repeat (daily, weekly, fortnightly, monthly, or on
chosen days of the week). Each
send covers the period since the previous one and goes to the addresses under
*Report recipients*, from ``WEEKLY_REPORT_FROM_EMAIL``. The email body shows
the report as an image, and the report is attached as a PDF and a PNG.

The page is laid out once, as a list of drawing operations, and then painted
twice: by ReportLab into the PDF and by Pillow into the PNG. Both are pure
Python and already dependencies, and painting the same operations keeps the
two copies identical.

What sends it:

* ``main.scheduler`` on App Service, where there is no Celery beat;
* Celery beat, every few minutes, wherever a broker is configured;
* ``manage.py send_weekly_report``, by hand or from any cron.

All three call ``send_report_if_due``, which claims the period's
``WeeklyReport`` log row before sending, so the report goes out once however
many of them run.
"""

import io
import logging
import math
import pathlib
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from email.mime.image import MIMEImage
from urllib.parse import urlparse

from django.conf import settings
from django.db.models import Count, F, Q, Sum
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger(__name__)

#: A claim older than this is treated as abandoned (the worker died mid-send)
#: and may be taken over; it is also the gap between retries after a failure.
CLAIM_TIMEOUT = timedelta(minutes=30)

#: Content-ID the email body uses to show the report image inline.
IMAGE_CID = 'weekly-report'
#: The report email is much wider than the others (600px), so the report image,
#: which is the whole point of it, is big enough to read without opening it.
EMAIL_WIDTH = 1200

# -- colours -------------------------------------------------------------------
# Brand colours dress the header only. The charts use the reference data-viz
# palette (blue/orange are its validated adjacent pair; the ageing bands are its
# blue ramp from step 250 up, which keeps every band clear of the surface), and
# every label, value and legend is in the text inks, never in a series colour.
BLACK = '#0A0A0A'
YELLOW = '#FFD200'
CYAN = '#00AEEF'
MAGENTA = '#EC008C'
WHITE = '#ffffff'

INK = '#191919'
SECONDARY = '#666666'
GRID = '#e7e7e7'
BASELINE = '#c2c2c2'
TILE = '#f6f6f7'
SUCCESS = '#006c10'
CRITICAL = '#dc3c3d'

SERIES_1 = '#257de0'  # blue: quotes won, the pipeline bars, sparkline accent
SERIES_2 = '#f47230'  # orange: payments received
SPARK = '#b5b5b5'  # de-emphasised sparkline
AGEING = ['#84b9f3', '#338ced', '#1b64be', '#0e3d7e']  # 0-30, 31-60, 61-90, 90+ days
UNDATED = '#c2c2c2'

PAGE_WIDTH = 595  # A4, in points
PAGE_HEIGHT = 842
MARGIN = 36
#: The PNG is drawn at this many pixels per point, sharp on a phone screen.
PNG_SCALE = 2
#: Periods of history behind the trend chart and the sparklines.
TREND_PERIODS = 8


# == the figures ==============================================================

def day_bounds(first, end):
    """Aware datetimes from the start of *first* to the start of *end*."""
    def midnight(day):
        return timezone.make_aware(datetime.combine(day, time.min))

    return midnight(first), midnight(end)


def period_label(first, end):
    """"7 Dec 2026", "1 – 7 Dec 2026" or "24 Nov – 30 Nov 2026" for [first, end)."""
    last = end - timedelta(days=1)
    if last <= first:
        return f'{first.day} {first:%b %Y}'
    if first.year != last.year:
        return f'{first.day} {first:%b %Y} – {last.day} {last:%b %Y}'
    if first.month != last.month:
        return f'{first.day} {first:%b} – {last.day} {last:%b %Y}'
    return f'{first.day} – {last.day} {last:%b %Y}'


def _short_label(first, repeat):
    """The trend chart's x-axis label for a period starting on *first*."""
    from .models import ReportSchedule

    if repeat == ReportSchedule.MONTHLY:
        return f'{first:%b}'
    if repeat == ReportSchedule.DAILY:
        return f'{first:%a} {first.day}'
    return f'{first.day} {first:%b}'


def _total(queryset, field_name):
    return queryset.aggregate(total=Sum(field_name))['total'] or Decimal('0')


def _period_figures(first, end):
    """The figures that are compared period on period, for [first, end)."""
    from .models import Payment, Quote

    start, stop = day_bounds(first, end)
    accepted = Quote.objects.filter(status=Quote.ACCEPTED, responded_at__gte=start, responded_at__lt=stop)
    payments = Payment.objects.filter(date__gte=first, date__lt=end)
    return {
        'start': first,
        'end': end,
        'requests': Quote.objects.filter(submitted_at__gte=start, submitted_at__lt=stop).count(),
        'accepted_count': accepted.count(),
        'accepted_value': _total(accepted, 'total'),
        'payments_count': payments.count(),
        'payments_value': _total(payments, 'amount'),
    }


@dataclass
class Report:
    period_start: object
    period_end: object
    period: str
    adjective: str  # "weekly"
    noun: str  # "week"
    repeat: str
    trend: list
    declined: int
    declined_value: Decimal
    requested_value: Decimal
    awaiting_approval: int
    awaiting_value: Decimal
    new_customers: int
    invoiced_count: int
    invoiced_value: Decimal
    outstanding: Decimal
    overdue_count: int
    overdue_value: Decimal
    ageing: list = field(default_factory=list)
    top_wins: list = field(default_factory=list)
    chase_up: list = field(default_factory=list)
    generated_at: object = None

    @property
    def current(self):
        return self.trend[-1]

    @property
    def previous(self):
        return self.trend[-2]

    @property
    def filename_stem(self):
        return f'inkpro-{self.adjective}-report-{self.period_start.isoformat()}'


def _ageing(unpaid):
    """Unpaid balances by days since the invoice date: [(label, amount, colour)]."""
    today = timezone.localdate()
    bands = [Decimal('0')] * 4
    undated = Decimal('0')
    for invoice_date, balance in unpaid.values_list('date', 'balance'):
        if invoice_date is None:
            undated += balance
            continue
        days = (today - invoice_date).days
        bands[0 if days <= 30 else 1 if days <= 60 else 2 if days <= 90 else 3] += balance
    rows = list(zip(('0–30 days', '31–60 days', '61–90 days', 'Over 90 days'), bands, AGEING))
    if undated:
        rows.append(('No invoice date', undated, UNDATED))
    return rows


def build_report(schedule, index):
    """Gather everything send number *index* of *schedule* reports on."""
    from .models import Customer, Invoice, Quote

    first, end = schedule.period(index)
    start, stop = day_bounds(first, end)
    invoiced = Invoice.objects.filter(date__gte=first, date__lt=end)
    unpaid = Invoice.objects.exclude(payment_status__in=[Invoice.PAID, Invoice.TBC]).filter(balance__gt=0)
    overdue_cutoff = timezone.localdate() - timedelta(days=Invoice.PAYMENT_TERMS_DAYS)
    overdue = unpaid.filter(date__lt=overdue_cutoff)
    invoiced_totals = invoiced.aggregate(n=Count('id'), total=Sum('invoice_amount'))
    overdue_totals = overdue.aggregate(n=Count('id'), total=Sum('balance'))
    declined = Quote.objects.filter(status=Quote.DECLINED, responded_at__gte=start, responded_at__lt=stop)
    awaiting = Quote.objects.awaiting_staff()

    return Report(
        period_start=first,
        period_end=end,
        period=period_label(first, end),
        adjective=schedule.adjective,
        noun=schedule.noun,
        repeat=schedule.repeat,
        trend=[
            _period_figures(*schedule.period(index - back))
            for back in range(TREND_PERIODS - 1, -1, -1)
        ],
        declined=declined.count(),
        declined_value=_total(declined, 'total'),
        requested_value=_total(
            Quote.objects.filter(submitted_at__gte=start, submitted_at__lt=stop), 'total'
        ),
        awaiting_approval=awaiting.count(),
        awaiting_value=_total(awaiting, 'total'),
        new_customers=Customer.objects.filter(created_at__gte=start, created_at__lt=stop).count(),
        invoiced_count=invoiced_totals['n'] or 0,
        invoiced_value=invoiced_totals['total'] or Decimal('0'),
        outstanding=_total(unpaid, 'balance'),
        overdue_count=overdue_totals['n'] or 0,
        overdue_value=overdue_totals['total'] or Decimal('0'),
        ageing=_ageing(unpaid),
        top_wins=list(
            Quote.objects.filter(status=Quote.ACCEPTED, responded_at__gte=start, responded_at__lt=stop)
            .select_related('customer__user')
            .order_by('-total')[:4]
        ),
        chase_up=list(overdue.select_related('customer__user').order_by('-balance')[:4]),
        generated_at=timezone.localtime(),
    )


# == layout ===================================================================

def _font_files():
    """(regular, bold) TrueType paths for the report: Bitstream Vera.

    ReportLab ships Vera, so it is on every host that can draw the report at
    all, with the same metrics everywhere. Relying on system fonts did not
    work: App Service has none of the usual ones, and Pillow's built-in
    fallback has no bold and no en dash or minus sign.
    """
    import reportlab

    folder = pathlib.Path(reportlab.__file__).parent / 'fonts'
    return str(folder / 'Vera.ttf'), str(folder / 'VeraBd.ttf')


def _pdf_fonts():
    """Register Vera with ReportLab once; returns the (regular, bold) names."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if 'ReportSans' not in pdfmetrics.getRegisteredFontNames():
        regular, bold = _font_files()
        pdfmetrics.registerFont(TTFont('ReportSans', regular))
        pdfmetrics.registerFont(TTFont('ReportSans-Bold', bold))
    return 'ReportSans', 'ReportSans-Bold'


def _logo_on_dark():
    from django.contrib.staticfiles import finders

    from .context_processors import LOGO_ON_DARK

    found = finders.find(LOGO_ON_DARK) or pathlib.Path(settings.STATIC_ROOT or '', LOGO_ON_DARK)
    found = pathlib.Path(found)
    return found if found.is_file() else None


class Page:
    """A page described as drawing operations, in points from the top left."""

    def __init__(self):
        from reportlab.pdfbase import pdfmetrics

        self.fonts = dict(zip(('regular', 'bold'), _pdf_fonts()))
        self._width = pdfmetrics.stringWidth
        self.ops = []
        self.height = PAGE_HEIGHT

    def width_of(self, text, weight, size):
        return self._width(text, self.fonts[weight], size)

    def fit(self, text, weight, size, max_width):
        """*text*, shortened with an ellipsis until it fits *max_width*.

        A little slack is kept for the PNG's rounding to whole pixels.
        """
        max_width *= 0.97
        if self.width_of(text, weight, size) <= max_width:
            return text
        while text and self.width_of(text + '…', weight, size) > max_width:
            text = text[:-1]
        return text.rstrip() + '…'

    def rect(self, x, y, w, h, fill, radius=0):
        self.ops.append(('rect', x, y, w, h, fill, radius))

    def bar(self, x, y, w, h, fill, radius=2, rounded='top'):
        """A data bar: rounded at its data end (top or right), square at the baseline."""
        if w > 0 and h > 0:
            self.ops.append(('bar', x, y, w, h, fill, radius, rounded))

    def line(self, x1, y1, x2, y2, color, width=0.5):
        self.ops.append(('line', x1, y1, x2, y2, color, width))

    def polyline(self, points, color, width=1):
        self.ops.append(('poly', tuple(points), color, width))

    def circle(self, cx, cy, r, fill):
        self.ops.append(('circle', cx, cy, r, fill))

    def text(self, x, y, text, *, size=9, weight='regular', color=INK, align='left'):
        """*y* is the baseline."""
        self.ops.append(('text', x, y, str(text), size, weight, color, align))

    def image(self, path, x, y, w, h):
        self.ops.append(('image', str(path), x, y, w, h))


def _money(value):
    return f'${value:,.2f}'


def _compact(value):
    """$1,284 / $12.9K / $4.2M, for tiles and axes."""
    value = Decimal(value)
    if abs(value) >= 1_000_000:
        return f'${value / 1_000_000:,.1f}M'.replace('.0M', 'M')
    if abs(value) >= 10_000:
        return f'${value / 1_000:,.1f}K'.replace('.0K', 'K')
    return f'${value:,.0f}'


def _delta(now, before, noun, money=False):
    """("+3 vs last week", ink) for a period-on-period comparison."""
    earlier = 'the day before' if noun == 'day' else f'last {noun}'
    diff = now - before
    if not diff:
        return f'Same as {earlier}', SECONDARY
    amount = _compact(abs(diff)) if money else f'{abs(diff):,}'
    return f'{"+" if diff > 0 else "−"}{amount} vs {earlier}', SUCCESS if diff > 0 else CRITICAL


def _nice_scale(peak, intervals=4):
    """(step, top) for an axis from zero that clears *peak* in clean steps."""
    peak = float(peak)
    if peak <= 0:
        return 1.0, float(intervals)
    raw = peak / intervals
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiple in (1, 2, 2.5, 5, 10):
        step = multiple * magnitude
        if step >= raw:
            break
    return step, step * math.ceil(peak / step)


def _section(page, y, title):
    """A section heading with a hairline under it. Returns the y below it."""
    page.text(MARGIN, y, title.upper(), size=7.5, weight='bold', color=SECONDARY)
    page.line(MARGIN, y + 6, PAGE_WIDTH - MARGIN, y + 6, GRID, 0.75)
    return y + 6


def _sparkline(page, x, y, w, h, values):
    """A de-emphasised line with the current week's point in the accent."""
    values = [float(v) for v in values]
    peak = max(values) or 1
    step = w / (len(values) - 1)
    points = [(x + i * step, y + h - (v / peak) * h) for i, v in enumerate(values)]
    page.polyline(points, SPARK, 1)
    cx, cy = points[-1]
    page.circle(cx, cy, 3.2, WHITE)  # the surface ring
    page.circle(cx, cy, 2.2, SERIES_1)


def _tiles(page, report, top):
    this, last, noun = report.current, report.previous, report.noun
    gap = 10
    width = (PAGE_WIDTH - 2 * MARGIN - 3 * gap) / 4
    height = 100
    pad = 11
    tiles = [
        ('Quote requests', f'{this["requests"]:,}', _delta(this['requests'], last['requests'], noun),
         [week['requests'] for week in report.trend]),
        ('Quotes won', _compact(this['accepted_value']),
         _delta(this['accepted_value'], last['accepted_value'], noun, money=True),
         [week['accepted_value'] for week in report.trend]),
        ('Payments received', _compact(this['payments_value']),
         _delta(this['payments_value'], last['payments_value'], noun, money=True),
         [week['payments_value'] for week in report.trend]),
        ('Outstanding', _compact(report.outstanding), None, None),
    ]
    for index, (label, value, delta, spark) in enumerate(tiles):
        x = MARGIN + index * (width + gap)
        page.rect(x, top, width, height, TILE, radius=6)
        page.text(x + pad, top + 18, label, size=8, color=SECONDARY)
        size = 21
        while size > 12 and page.width_of(value, 'bold', size) > width - 2 * pad:
            size -= 1
        page.text(x + pad, top + 46, value, size=size, weight='bold')
        if delta:
            text, colour = delta
            size = 7.5
            while size > 6.5 and page.width_of(text, 'regular', size) > (width - 2 * pad) * 0.97:
                size -= 0.25
            page.text(x + pad, top + 61, page.fit(text, 'regular', size, width - 2 * pad),
                      size=size, color=colour)
            _sparkline(page, x + pad, top + 70, width - 2 * pad, 18, spark)
        else:
            # Overdue share of what is owed: a thin meter, labelled beside it.
            share = float(report.overdue_value / report.outstanding) if report.outstanding else 0
            if report.overdue_count:
                note = f'{_compact(report.overdue_value)} overdue ({share:.0%})'
            else:
                note = 'Nothing overdue'
            page.text(x + pad, top + 61, page.fit(note, 'regular', 7.5, width - 2 * pad),
                      size=7.5, color=CRITICAL if report.overdue_count else SUCCESS)
            track = width - 2 * pad
            page.rect(x + pad, top + 76, track, 4, GRID, radius=2)
            if share:
                page.rect(x + pad, top + 76, max(track * share, 4), 4, CRITICAL, radius=2)
            page.text(x + pad, top + 92, f'{report.overdue_count} overdue invoice'
                      f'{"" if report.overdue_count == 1 else "s"}', size=7, color=SECONDARY)
    return top + height


def _legend(page, right, y, entries):
    """Swatch + name pairs, right-aligned to *right*, on baseline *y*."""
    x = right
    for name, colour in reversed(entries):
        x -= page.width_of(name, 'regular', 7.5)
        page.text(x, y, name, size=7.5, color=SECONDARY)
        x -= 12
        page.rect(x, y - 6.5, 8, 8, colour, radius=2)
        x -= 14


def _trend_chart(page, report, top):
    """Quotes won and payments received per week: grouped columns, one money axis."""
    left, right = MARGIN, PAGE_WIDTH - MARGIN
    page.text(left, top + 16, 'Quotes won and payments received', size=10, weight='bold')
    this = report.current
    page.text(left, top + 29,
              f'{report.adjective.capitalize()} totals, last {TREND_PERIODS} {report.noun}s. '
              f'This {report.noun}: {_money(this["accepted_value"])} won, '
              f'{_money(this["payments_value"])} received.', size=7.5, color=SECONDARY)
    _legend(page, right, top + 16, [('Quotes won', SERIES_1), ('Payments received', SERIES_2)])

    # A floor, so a quiet stretch reads $0-$1K rather than $0-$4.
    peak = max(max(max(w['accepted_value'], w['payments_value']) for w in report.trend), 1000)
    step, axis_top = _nice_scale(peak)
    plot_top, plot_bottom = top + 46, top + 166
    axis_width = max(page.width_of(_compact(axis_top), 'regular', 7), 20) + 8
    plot_left = left + axis_width
    plot_height = plot_bottom - plot_top

    ticks = int(round(axis_top / step))
    for i in range(ticks + 1):
        value = step * i
        y = plot_bottom - plot_height * value / axis_top
        if i:
            page.line(plot_left, y, right, y, GRID, 0.5)
        page.text(plot_left - 6, y + 2.5, _compact(value), size=7, color=SECONDARY, align='right')

    slot = (right - plot_left) / len(report.trend)
    bar_w = min(12, slot * 0.28)
    for index, week in enumerate(report.trend):
        centre = plot_left + slot * (index + 0.5)
        current = index == len(report.trend) - 1
        if current:
            page.rect(centre - slot / 2 + 3, plot_top - 4, slot - 6, plot_height + 4, '#f3f7fd', radius=4)
        for offset, value, colour in ((-bar_w - 1, week['accepted_value'], SERIES_1),
                                      (1, week['payments_value'], SERIES_2)):
            h = plot_height * float(value) / axis_top
            if value and h < 1:
                h = 1
            page.bar(centre + offset, plot_bottom - h, bar_w, h, colour, radius=2)
        page.text(centre, plot_bottom + 12, _short_label(week['start'], report.repeat), size=7,
                  weight='bold' if current else 'regular', color=INK if current else SECONDARY,
                  align='center')
    page.line(plot_left, plot_bottom, right, plot_bottom, BASELINE, 0.75)
    return plot_bottom + 14


def _pipeline_chart(page, report, x, top, width):
    """This week's quote flow: horizontal bars, count at the tip, value beside the label."""
    this = report.current
    page.text(x, top + 16, f'Quotes this {report.noun}', size=10, weight='bold')
    page.text(x, top + 29, 'Number of quotes, with their value', size=7.5, color=SECONDARY)
    rows = [
        ('Requested', this['requests'], report.requested_value),
        ('Accepted', this['accepted_count'], this['accepted_value']),
        ('Declined', report.declined, report.declined_value),
        ('Waiting on approval*', report.awaiting_approval, report.awaiting_value),
    ]
    label_w = 104
    bar_left = x + label_w
    bar_room = width - label_w - 26
    peak = max(count for _, count, _ in rows) or 1
    y = top + 46
    for label, count, value in rows:
        page.text(x, y + 8, label, size=8.5)
        page.text(x, y + 19, _money(value), size=7, color=SECONDARY)
        length = bar_room * count / peak
        page.bar(bar_left, y + 2, length, 11, SERIES_1, radius=2, rounded='right')
        page.text(bar_left + length + 5, y + 11, f'{count:,}', size=8.5, weight='bold')
        y += 30
    page.line(bar_left, top + 44, bar_left, y - 6, BASELINE, 0.75)
    page.text(x, y + 6, '*As of today.', size=6.5, color=SECONDARY)
    return y + 6


def _ageing_chart(page, report, x, top, width):
    """Receivables by age: one tall segmented bar and its legend."""
    page.text(x, top + 16, 'Money owed, by age', size=10, weight='bold')
    page.text(x, top + 29, f'{_money(report.outstanding)} unpaid, by days since the invoice date',
              size=7.5, color=SECONDARY)
    bar_top, bar_h = top + 44, 14
    total = sum(amount for _, amount, _ in report.ageing)
    if total:
        parts = [(name, amount, colour) for name, amount, colour in report.ageing if amount]
        gap = 1
        room = width - gap * (len(parts) - 1)
        cursor = x
        for name, amount, colour in parts:
            w = room * float(amount / total)
            page.rect(cursor, bar_top, w, bar_h, colour, radius=2)
            share = f'{amount / total:.0%}'
            if page.width_of(share, 'bold', 7) + 8 <= w:
                ink = INK if colour in (AGEING[0], UNDATED) else WHITE
                page.text(cursor + 4, bar_top + 9.8, share, size=7, weight='bold', color=ink)
            cursor += w + gap
    else:
        page.rect(x, bar_top, width, bar_h, GRID, radius=2)
    y = bar_top + bar_h + 8
    for name, amount, colour in report.ageing:
        y += 15
        page.rect(x, y - 7, 8, 8, colour, radius=2)
        page.text(x + 13, y, name, size=8, color=SECONDARY)
        if total:
            page.text(x + width - 74, y, f'{amount / total:.0%}', size=8, color=SECONDARY, align='right')
        page.text(x + width, y, _money(amount), size=8, weight='bold', align='right')
        page.line(x, y + 5, x + width, y + 5, GRID, 0.5)
    return y + 5


def _table(page, x, top, width, title, headings, rows, empty):
    """A small table: first column left, the others right-aligned."""
    page.text(x, top + 16, title, size=10, weight='bold')
    col_x = [x, x + width * 0.70, x + width]
    y = top + 34
    page.text(col_x[0], y, headings[0], size=7, weight='bold', color=SECONDARY)
    page.text(col_x[1], y, headings[1], size=7, weight='bold', color=SECONDARY, align='right')
    page.text(col_x[2], y, headings[2], size=7, weight='bold', color=SECONDARY, align='right')
    page.line(x, y + 5, x + width, y + 5, BASELINE, 0.75)
    if not rows:
        page.text(x, y + 22, empty, size=8.5, color=SECONDARY)
        return y + 30
    for first, middle, last in rows:
        y += 19
        room = col_x[1] - x - page.width_of(middle, 'regular', 8) - 10
        page.text(col_x[0], y, page.fit(first, 'regular', 8.5, room), size=8.5)
        page.text(col_x[1], y, middle, size=8, color=SECONDARY, align='right')
        page.text(col_x[2], y, last, size=8.5, weight='bold', align='right')
        page.line(x, y + 6, x + width, y + 6, GRID, 0.5)
    return y + 6


def layout(report):
    """Lay the report out on one A4 page and return it."""
    page = Page()
    right = PAGE_WIDTH - MARGIN

    # -- header --------------------------------------------------------------
    page.rect(0, 0, PAGE_WIDTH, 70, BLACK)
    logo = _logo_on_dark()
    if logo:
        from PIL import Image as PILImage

        with PILImage.open(logo) as img:
            img_w, img_h = img.size
        page.image(logo, MARGIN, 17, 36 * img_w / img_h, 36)
    else:
        page.text(MARGIN, 44, 'InkPro', size=22, weight='bold', color=YELLOW)
    page.text(right, 30, f'{report.adjective.upper()} MANAGEMENT REPORT', size=7, weight='bold', color=YELLOW, align='right')
    page.text(right, 50, report.period, size=15, weight='bold', color=WHITE, align='right')
    third = PAGE_WIDTH / 3
    for index, colour in enumerate((CYAN, MAGENTA, YELLOW)):
        page.rect(third * index, 70, third + 1, 3, colour)

    # -- summary -------------------------------------------------------------
    y = _section(page, 100, 'Summary')
    y = _tiles(page, report, y + 12)

    # -- trend ---------------------------------------------------------------
    y = _section(page, y + 30, f'Last {TREND_PERIODS} {report.noun}s')
    y = _trend_chart(page, report, y + 4)

    # -- quotes and receivables ----------------------------------------------
    gap = 28
    col_w = (PAGE_WIDTH - 2 * MARGIN - gap) / 2
    second = MARGIN + col_w + gap
    y = _section(page, y + 28, 'Quotes and money owed')
    y = max(
        _pipeline_chart(page, report, MARGIN, y + 4, col_w),
        _ageing_chart(page, report, second, y + 4, col_w),
    )

    # -- the names behind the numbers ----------------------------------------
    y = _section(page, y + 28, 'Worth a look')
    wins = [(quote.contact_name or 'Guest', quote.quote_number, _money(quote.total))
            for quote in report.top_wins]
    chase = [(invoice.client, f'{invoice.days_overdue} days', _money(invoice.balance))
             for invoice in report.chase_up]
    _table(page, MARGIN, y + 4, col_w, f'Biggest wins this {report.noun}',
           ('CLIENT', 'QUOTE', 'VALUE'), wins, f'No quotes accepted this {report.noun}.')
    _table(page, second, y + 4, col_w, 'Largest overdue balances', ('CLIENT', 'OVERDUE', 'BALANCE'),
           chase, 'Nothing overdue.')

    # -- footer --------------------------------------------------------------
    footer = PAGE_HEIGHT - 30
    host = urlparse(settings.SITE_URL).netloc or settings.SITE_URL
    generated = report.generated_at or timezone.localtime()
    page.line(MARGIN, footer, right, footer, GRID, 0.75)
    page.text(MARGIN, footer + 14, 'InkPro · Think Ink, Think Pro · Internal', size=7, color=SECONDARY)
    page.text(right, footer + 14,
              f'Generated {generated.day} {generated:%b %Y, %H:%M} · {host}',
              size=7, color=SECONDARY, align='right')
    return page


# == painting =================================================================

def _bar_parts(x, y, w, h, radius, rounded):
    """A bar as a rounded rectangle plus a square patch over its baseline end."""
    radius = min(radius, w / 2, h / 2)
    if rounded == 'right':
        return radius, (x, y, max(w - radius, 0), h)
    return radius, (x, y + radius, w, max(h - radius, 0))


def render_pdf(page, title='InkPro weekly report') -> bytes:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    height = page.height
    pdf = canvas.Canvas(buffer, pagesize=(PAGE_WIDTH, height))
    pdf.setTitle(title)
    pdf.setAuthor('InkPro')

    def box(x, y, w, h, fill, radius=0):
        pdf.setFillColor(HexColor(fill))
        if radius:
            pdf.roundRect(x, height - y - h, w, h, radius, stroke=0, fill=1)
        else:
            pdf.rect(x, height - y - h, w, h, stroke=0, fill=1)

    for op in page.ops:
        kind = op[0]
        if kind == 'rect':
            _, x, y, w, h, fill, radius = op
            box(x, y, w, h, fill, min(radius, w / 2, h / 2))
        elif kind == 'bar':
            _, x, y, w, h, fill, radius, rounded = op
            radius, square = _bar_parts(x, y, w, h, radius, rounded)
            box(x, y, w, h, fill, radius)
            box(*square, fill)
        elif kind == 'line':
            _, x1, y1, x2, y2, colour, width = op
            pdf.setStrokeColor(HexColor(colour))
            pdf.setLineWidth(width)
            pdf.line(x1, height - y1, x2, height - y2)
        elif kind == 'poly':
            _, points, colour, width = op
            path = pdf.beginPath()
            path.moveTo(points[0][0], height - points[0][1])
            for px_, py_ in points[1:]:
                path.lineTo(px_, height - py_)
            pdf.setStrokeColor(HexColor(colour))
            pdf.setLineWidth(width)
            pdf.setLineJoin(1)
            pdf.setLineCap(1)
            pdf.drawPath(path, stroke=1, fill=0)
        elif kind == 'circle':
            _, cx, cy, r, fill = op
            pdf.setFillColor(HexColor(fill))
            pdf.circle(cx, height - cy, r, stroke=0, fill=1)
        elif kind == 'text':
            _, x, y, text, size, weight, colour, align = op
            pdf.setFont(page.fonts[weight], size)
            pdf.setFillColor(HexColor(colour))
            draw = {'left': pdf.drawString, 'right': pdf.drawRightString,
                    'center': pdf.drawCentredString}[align]
            draw(x, height - y, text)
        elif kind == 'image':
            _, path, x, y, w, h = op
            pdf.drawImage(ImageReader(path), x, height - y - h, w, h, mask='auto')
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def render_png(page, scale=PNG_SCALE) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    files = _font_files()
    fonts = {}

    def font(weight, size):
        key = (weight, size)
        if key not in fonts:
            pixels = round(size * scale)
            fonts[key] = ImageFont.truetype(files[weight == 'bold'], pixels)
        return fonts[key]

    def px(value):
        return round(value * scale)

    image = Image.new('RGB', (px(PAGE_WIDTH), px(page.height)), WHITE)
    draw = ImageDraw.Draw(image)

    def box(x, y, w, h, fill, radius=0):
        if w <= 0 or h <= 0:
            return
        corners = [px(x), px(y), max(px(x + w) - 1, px(x)), max(px(y + h) - 1, px(y))]
        if radius:
            draw.rounded_rectangle(corners, radius=px(radius), fill=fill)
        else:
            draw.rectangle(corners, fill=fill)

    for op in page.ops:
        kind = op[0]
        if kind == 'rect':
            _, x, y, w, h, fill, radius = op
            box(x, y, w, h, fill, min(radius, w / 2, h / 2))
        elif kind == 'bar':
            _, x, y, w, h, fill, radius, rounded = op
            radius, square = _bar_parts(x, y, w, h, radius, rounded)
            box(x, y, w, h, fill, radius)
            box(*square, fill)
        elif kind == 'line':
            _, x1, y1, x2, y2, colour, width = op
            draw.line([px(x1), px(y1), px(x2), px(y2)], fill=colour, width=max(1, px(width)))
        elif kind == 'poly':
            _, points, colour, width = op
            draw.line([(px(a), px(b)) for a, b in points], fill=colour,
                      width=max(1, px(width)), joint='curve')
        elif kind == 'circle':
            _, cx, cy, r, fill = op
            draw.ellipse([px(cx - r), px(cy - r), px(cx + r), px(cy + r)], fill=fill)
        elif kind == 'text':
            _, x, y, text, size, weight, colour, align = op
            anchor = {'left': 'ls', 'right': 'rs', 'center': 'ms'}[align]
            draw.text((px(x), px(y)), text, font=font(weight, size), fill=colour, anchor=anchor)
        elif kind == 'image':
            _, path, x, y, w, h = op
            with Image.open(path) as source:
                logo = source.convert('RGBA').resize((px(w), px(h)), Image.LANCZOS)
            image.paste(logo, (px(x), px(y)), logo)
    buffer = io.BytesIO()
    image.save(buffer, format='PNG', optimize=True)
    return buffer.getvalue()


def render(report):
    """``(pdf_bytes, png_bytes)`` for *report*."""
    page = layout(report)
    return render_pdf(page, title=f'InkPro weekly report: {report.period}'), render_png(page)


# == sending ==================================================================

def active_recipients():
    from .models import ReportRecipient

    return list(ReportRecipient.objects.filter(is_active=True).values_list('email', flat=True))


def send_report(schedule, index, recipients):
    """Build send number *index* of *schedule* and email it to *recipients*."""
    from .emails import send_branded_email
    from .models import EmailTemplate

    report = build_report(schedule, index)
    pdf, png = render(report)
    stem = report.filename_stem
    inline = MIMEImage(png, 'png')
    inline.add_header('Content-ID', f'<{IMAGE_CID}>')
    inline.add_header('Content-Disposition', 'inline', filename=f'{stem}-preview.png')
    return send_branded_email(
        to=list(recipients),
        key=EmailTemplate.WEEKLY_REPORT,
        template='main/email/weekly_report.html',
        context={
            'report': report,
            'image_cid': IMAGE_CID,
            'dashboard_url': f"{settings.SITE_URL}{reverse('staff_dashboard')}",
            'email_width': EMAIL_WIDTH,
            'image_width': EMAIL_WIDTH - 2 * 12,
        },
        attachments=[
            inline,
            (f'{stem}.pdf', pdf, 'application/pdf'),
            (f'{stem}.png', png, 'image/png'),
        ],
        from_email=settings.WEEKLY_REPORT_FROM_EMAIL,
        period=report.period,
        frequency=report.adjective,
    )


def purge_report_history(now=None):
    """Delete report history older than ``WeeklyReport.KEEP_FOR``. Returns the count."""
    from .models import WeeklyReport

    now = now or timezone.now()
    cutoff = now - WeeklyReport.KEEP_FOR
    old = Q(claimed_at__lt=cutoff) | Q(claimed_at__isnull=True, period_end__lt=cutoff.date())
    deleted, _ = WeeklyReport.objects.filter(old).delete()
    if deleted:
        logger.info('Deleted %s report history row(s) older than %s.', deleted, cutoff)
    return deleted


def send_report_if_due(now=None):
    """Send the scheduled report that is due, unless it has gone out already.

    Returns the ``WeeklyReport`` log row when this call sent it, otherwise
    None. Safe to call as often as you like, from as many processes as you like.
    """
    from .models import ReportSchedule, WeeklyReport

    now = now or timezone.now()
    purge_report_history(now)
    schedule = ReportSchedule.load()
    index = schedule.due_index(now)
    if index is None:
        return None
    recipients = active_recipients()
    if not recipients:
        logger.info('Report not sent: no active report recipients in the admin.')
        return None

    first, end = schedule.period(index)
    row, _ = WeeklyReport.objects.get_or_create(period_start=first, period_end=end)
    if row.sent_at or row.attempts >= WeeklyReport.MAX_ATTEMPTS:
        return None
    # Claim the period. The update only matches while nobody else holds a
    # live claim, so exactly one caller gets a row back.
    claimed = (
        WeeklyReport.objects.filter(pk=row.pk, sent_at__isnull=True, attempts=row.attempts)
        .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=now - CLAIM_TIMEOUT))
        .update(attempts=F('attempts') + 1, claimed_at=now)
    )
    if not claimed:
        return None

    row.refresh_from_db()
    try:
        send_report(schedule, index, recipients)
    except Exception as exc:
        logger.exception('Report for %s failed (attempt %s).', row, row.attempts)
        row.error = f'{type(exc).__name__}: {exc}'[:2000]
        row.save(update_fields=['error'])
        return None
    row.sent_at = timezone.now()
    row.recipients = '\n'.join(recipients)
    row.error = ''
    row.save(update_fields=['sent_at', 'recipients', 'error'])
    logger.info('Report for %s sent to %s.', row, ', '.join(recipients))
    return row
