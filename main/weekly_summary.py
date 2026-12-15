"""The weekly report: everything from Monday to Saturday, on one page.

Separate from the management report in ``main.weekly_report``, with its own
admin pages: *Weekly report schedule* (on/off, the day of the week and the
time it goes out, Apia time), *Weekly report recipients* and *Weekly report
history*. Each send covers the Monday-to-Saturday week ending on or before
the send day (see ``WeeklySummarySchedule.week_for``).

The page reuses the management report's drawing kit: it is laid out once as
drawing operations and painted into a PDF (ReportLab) and a PNG (Pillow). The
email shows the PNG inline and attaches both.

What sends it: the in-process scheduler (``main.scheduler``), Celery beat
(``main.send_weekly_summary_task``) or ``manage.py send_weekly_summary``. All
call ``send_summary_if_due``, which claims the week's ``WeeklySummaryLog`` row
first, so the report goes out once however many of them run.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from email.mime.image import MIMEImage
from urllib.parse import urlparse

from django.conf import settings
from django.db.models import Count, F, Q, Sum
from django.urls import reverse
from django.utils import timezone

from .weekly_report import (
    BASELINE,
    BLACK,
    CLAIM_TIMEOUT,
    CRITICAL,
    CYAN,
    EMAIL_WIDTH,
    GRID,
    INK,
    MAGENTA,
    MARGIN,
    PAGE_HEIGHT,
    PAGE_WIDTH,
    SECONDARY,
    SERIES_1,
    SERIES_2,
    SUCCESS,
    TILE,
    WHITE,
    YELLOW,
    Page,
    _ageing,
    _compact,
    _delta,
    _legend,
    _logo_on_dark,
    _money,
    _nice_scale,
    _section,
    _table,
    _total,
    day_bounds,
    period_label,
    render_pdf,
    render_png,
)

logger = logging.getLogger(__name__)

IMAGE_CID = 'weekly-summary'
#: Rows shown in the by-service and by-method charts; the rest are summed as "Other".
MAX_BARS = 6
#: Rows in the "worth a look" tables.
MAX_ROWS = 5


# == the figures ==============================================================

def _week_figures(first, end):
    """The headline figures for [first, end), compared week on week."""
    from .models import Customer, Invoice, Payment, Quote

    start, stop = day_bounds(first, end)
    accepted = Quote.objects.filter(status=Quote.ACCEPTED, responded_at__gte=start, responded_at__lt=stop)
    invoiced = Invoice.objects.filter(date__gte=first, date__lt=end)
    payments = Payment.objects.filter(date__gte=first, date__lt=end)
    return {
        'requests': Quote.objects.filter(submitted_at__gte=start, submitted_at__lt=stop).count(),
        'sent': Quote.objects.filter(sent_at__gte=start, sent_at__lt=stop).count(),
        'accepted_count': accepted.count(),
        'accepted_value': _total(accepted, 'total'),
        'declined': Quote.objects.filter(
            status=Quote.DECLINED, responded_at__gte=start, responded_at__lt=stop
        ).count(),
        'new_customers': Customer.objects.filter(created_at__gte=start, created_at__lt=stop).count(),
        'invoiced_count': invoiced.count(),
        'invoiced_value': _total(invoiced, 'invoice_amount'),
        'payments_count': payments.count(),
        'payments_value': _total(payments, 'amount'),
    }


def _day_figures(day):
    """One row of the day-by-day table."""
    from .models import Invoice, Payment, Quote

    start, stop = day_bounds(day, day + timedelta(days=1))
    accepted = Quote.objects.filter(status=Quote.ACCEPTED, responded_at__gte=start, responded_at__lt=stop)
    return {
        'day': day,
        'requests': Quote.objects.filter(submitted_at__gte=start, submitted_at__lt=stop).count(),
        'sent': Quote.objects.filter(sent_at__gte=start, sent_at__lt=stop).count(),
        'accepted_count': accepted.count(),
        'accepted_value': _total(accepted, 'total'),
        'invoiced_value': _total(Invoice.objects.filter(date=day), 'invoice_amount'),
        'payments_value': _total(Payment.objects.filter(date=day), 'amount'),
    }


def _top_with_other(rows):
    """*rows* of (label, amount, count), largest first, the tail folded into "Other"."""
    rows = sorted(rows, key=lambda row: row[1], reverse=True)
    if len(rows) <= MAX_BARS:
        return rows
    head, tail = rows[:MAX_BARS - 1], rows[MAX_BARS - 1:]
    return head + [('Other', sum(r[1] for r in tail), sum(r[2] for r in tail))]


@dataclass
class Summary:
    week_start: object
    week_end: object  # the Sunday after: [week_start, week_end)
    period: str
    this: dict
    last: dict
    days: list
    by_service: list
    by_method: list
    awaiting_approval: int
    awaiting_value: Decimal
    outstanding: Decimal
    overdue_count: int
    overdue_value: Decimal
    ageing: list = field(default_factory=list)
    top_wins: list = field(default_factory=list)
    chase_up: list = field(default_factory=list)
    generated_at: object = None
    #: What the shared email template calls the report.
    adjective: str = 'weekly'

    @property
    def filename_stem(self):
        return f'inkpro-weekly-report-{self.week_start.isoformat()}'


def build_summary(week_start):
    """Gather everything the report for the week starting Monday *week_start* shows."""
    from .models import Invoice, Payment, Quote, QuoteItem

    first, end = week_start, week_start + timedelta(days=6)
    start, stop = day_bounds(first, end)
    accepted = Quote.objects.filter(status=Quote.ACCEPTED, responded_at__gte=start, responded_at__lt=stop)

    services = (
        QuoteItem.objects.filter(quote__in=accepted)
        .values('category__name')
        .annotate(amount=Sum('line_total'), n=Count('quote', distinct=True))
    )
    methods = dict(Invoice.PAYMENT_METHOD_CHOICES)
    payments = (
        Payment.objects.filter(date__gte=first, date__lt=end)
        .values('method')
        .annotate(amount=Sum('amount'), n=Count('id'))
    )

    unpaid = Invoice.objects.exclude(payment_status__in=[Invoice.PAID, Invoice.TBC]).filter(balance__gt=0)
    overdue = unpaid.filter(date__lt=timezone.localdate() - timedelta(days=Invoice.PAYMENT_TERMS_DAYS))
    overdue_totals = overdue.aggregate(n=Count('id'), total=Sum('balance'))
    awaiting = Quote.objects.awaiting_staff()

    return Summary(
        week_start=first,
        week_end=end,
        period=period_label(first, end),
        this=_week_figures(first, end),
        last=_week_figures(first - timedelta(days=7), end - timedelta(days=7)),
        days=[_day_figures(first + timedelta(days=offset)) for offset in range(6)],
        by_service=_top_with_other(
            [(row['category__name'], row['amount'] or Decimal('0'), row['n']) for row in services]
        ),
        by_method=_top_with_other(
            [(methods.get(row['method'], 'Not recorded'), row['amount'] or Decimal('0'), row['n'])
             for row in payments]
        ),
        awaiting_approval=awaiting.count(),
        awaiting_value=_total(awaiting, 'total'),
        outstanding=_total(unpaid, 'balance'),
        overdue_count=overdue_totals['n'] or 0,
        overdue_value=overdue_totals['total'] or Decimal('0'),
        ageing=_ageing(unpaid),
        top_wins=list(accepted.select_related('customer__user').order_by('-total')[:MAX_ROWS]),
        chase_up=list(overdue.select_related('customer__user').order_by('-balance')[:MAX_ROWS]),
        generated_at=timezone.localtime(),
    )


# == layout ===================================================================

def _tiles(page, summary, top):
    """Two rows of four headline figures, the first six against last week."""
    this, last = summary.this, summary.last
    overdue = (f'{_compact(summary.overdue_value)} overdue' if summary.overdue_count
               else 'Nothing overdue')
    tiles = [
        ('Quote requests', f'{this["requests"]:,}', _delta(this['requests'], last['requests'], 'week')),
        ('Quotes sent', f'{this["sent"]:,}', _delta(this['sent'], last['sent'], 'week')),
        ('Quotes won', _compact(this['accepted_value']),
         _delta(this['accepted_value'], last['accepted_value'], 'week', money=True)),
        ('New customers', f'{this["new_customers"]:,}',
         _delta(this['new_customers'], last['new_customers'], 'week')),
        ('Invoiced', _compact(this['invoiced_value']),
         _delta(this['invoiced_value'], last['invoiced_value'], 'week', money=True)),
        ('Payments received', _compact(this['payments_value']),
         _delta(this['payments_value'], last['payments_value'], 'week', money=True)),
        ('Owed to InkPro', _compact(summary.outstanding),
         (overdue, CRITICAL if summary.overdue_count else SUCCESS)),
        ('Waiting on staff', f'{summary.awaiting_approval:,}',
         (f'{_compact(summary.awaiting_value)} in quotes, today', SECONDARY)),
    ]
    gap, height, pad = 10, 64, 11
    width = (PAGE_WIDTH - 2 * MARGIN - 3 * gap) / 4
    for index, (label, value, (note, colour)) in enumerate(tiles):
        x = MARGIN + (index % 4) * (width + gap)
        y = top + (index // 4) * (height + gap)
        page.rect(x, y, width, height, TILE, radius=6)
        page.text(x + pad, y + 17, label, size=8, color=SECONDARY)
        size = 19
        while size > 12 and page.width_of(value, 'bold', size) > width - 2 * pad:
            size -= 1
        page.text(x + pad, y + 40, value, size=size, weight='bold')
        size = 7.5
        while size > 6.5 and page.width_of(note, 'regular', size) > (width - 2 * pad) * 0.97:
            size -= 0.25
        page.text(x + pad, y + 54, page.fit(note, 'regular', size, width - 2 * pad),
                  size=size, color=colour)
    return top + 2 * height + gap


def _daily_chart(page, summary, top):
    """Quotes won and payments received each day: grouped columns, one money axis."""
    left, right = MARGIN, PAGE_WIDTH - MARGIN
    page.text(left, top + 16, 'Quotes won and payments received, by day', size=10, weight='bold')
    _legend(page, right, top + 16, [('Quotes won', SERIES_1), ('Payments received', SERIES_2)])

    peak = max(max(max(d['accepted_value'], d['payments_value']) for d in summary.days), 1000)
    step, axis_top = _nice_scale(peak)
    plot_top, plot_bottom = top + 32, top + 132
    plot_left = left + max(page.width_of(_compact(axis_top), 'regular', 7), 20) + 8
    plot_height = plot_bottom - plot_top
    for i in range(int(round(axis_top / step)) + 1):
        value = step * i
        y = plot_bottom - plot_height * value / axis_top
        if i:
            page.line(plot_left, y, right, y, GRID, 0.5)
        page.text(plot_left - 6, y + 2.5, _compact(value), size=7, color=SECONDARY, align='right')

    slot = (right - plot_left) / len(summary.days)
    bar_w = min(16, slot * 0.22)
    for index, day in enumerate(summary.days):
        centre = plot_left + slot * (index + 0.5)
        for offset, value, colour in ((-bar_w - 1, day['accepted_value'], SERIES_1),
                                      (1, day['payments_value'], SERIES_2)):
            h = plot_height * float(value) / axis_top
            if value and h < 1:
                h = 1
            page.bar(centre + offset, plot_bottom - h, bar_w, h, colour, radius=2)
        page.text(centre, plot_bottom + 12, f'{day["day"]:%a} {day["day"].day}', size=7,
                  color=SECONDARY, align='center')
    page.line(plot_left, plot_bottom, right, plot_bottom, BASELINE, 0.75)
    return plot_bottom + 14


def _daily_table(page, summary, top):
    """Every day's figures, with the week's totals underneath."""
    left, right = MARGIN, PAGE_WIDTH - MARGIN
    columns = [  # (heading, key, money, right edge)
        ('REQUESTS', 'requests', False, left + 170),
        ('QUOTES SENT', 'sent', False, left + 240),
        ('QUOTES WON', 'accepted_count', False, left + 310),
        ('WON VALUE', 'accepted_value', True, left + 385),
        ('INVOICED', 'invoiced_value', True, left + 455),
        ('RECEIVED', 'payments_value', True, right),
    ]
    y = top + 14
    page.text(left, y, 'DAY', size=7, weight='bold', color=SECONDARY)
    for heading, _, _, edge in columns:
        page.text(edge, y, heading, size=7, weight='bold', color=SECONDARY, align='right')
    page.line(left, y + 5, right, y + 5, BASELINE, 0.75)

    def row(label, figures, weight='regular'):
        nonlocal y
        y += 17
        page.text(left, y, label, size=8.5, weight=weight)
        for _, key, money, edge in columns:
            value = figures[key]
            text = _money(value) if money else f'{value:,}'
            colour = INK if value else SECONDARY
            page.text(edge, y, text, size=8.5, weight=weight, color=colour, align='right')

    for day in summary.days:
        row(f'{day["day"]:%A} {day["day"].day} {day["day"]:%b}', day)
        page.line(left, y + 6, right, y + 6, GRID, 0.5)
    y += 3
    row('Week', summary.this, weight='bold')
    return y + 6


def _bars(page, x, top, width, title, subtitle, rows, empty, colour):
    """Horizontal bars, one per row: label above, amount at the tip, count beside it."""
    page.text(x, top + 16, title, size=10, weight='bold')
    page.text(x, top + 29, subtitle, size=7.5, color=SECONDARY)
    y = top + 44
    if not rows:
        page.text(x, y + 10, empty, size=8.5, color=SECONDARY)
        return y + 18
    peak = max(amount for _, amount, _ in rows) or 1
    room = width - 66
    for label, amount, count in rows:
        page.text(x, y + 8, page.fit(label, 'regular', 8.5, width - 40), size=8.5)
        page.text(x + width, y + 8, f'{count:,}×', size=7, color=SECONDARY, align='right')
        length = room * float(amount / peak) if amount > 0 else 0
        page.bar(x, y + 12, length, 9, colour, radius=2, rounded='right')
        page.text(x + length + 5, y + 19.5, _compact(amount), size=8, weight='bold')
        y += 29
    return y


def _ageing_bar(page, summary, x, top, width):
    """What is owed, split by age, as one segmented bar with a legend."""
    page.text(x, top + 16, 'Money owed, by age', size=10, weight='bold')
    page.text(x, top + 29, f'{_money(summary.outstanding)} unpaid, by days since the invoice date',
              size=7.5, color=SECONDARY)
    bar_top, bar_h = top + 42, 12
    total = sum(amount for _, amount, _ in summary.ageing)
    if total:
        parts = [part for part in summary.ageing if part[1]]
        room = width - (len(parts) - 1)
        cursor = x
        for _, amount, colour in parts:
            w = room * float(amount / total)
            page.rect(cursor, bar_top, w, bar_h, colour, radius=2)
            cursor += w + 1
    else:
        page.rect(x, bar_top, width, bar_h, GRID, radius=2)
    y = bar_top + bar_h + 4
    for name, amount, colour in summary.ageing:
        y += 14
        page.rect(x, y - 7, 8, 8, colour, radius=2)
        page.text(x + 13, y, name, size=8, color=SECONDARY)
        page.text(x + width, y, _money(amount), size=8, weight='bold', align='right')
    return y + 4


def layout(summary):
    """Lay the report out and return the page; it grows past A4 only if it must."""
    page = Page()
    right = PAGE_WIDTH - MARGIN
    gap = 28
    col_w = (PAGE_WIDTH - 2 * MARGIN - gap) / 2
    second = MARGIN + col_w + gap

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
    page.text(right, 30, 'WEEKLY REPORT · MONDAY TO SATURDAY', size=7, weight='bold',
              color=YELLOW, align='right')
    page.text(right, 50, summary.period, size=15, weight='bold', color=WHITE, align='right')
    third = PAGE_WIDTH / 3
    for index, colour in enumerate((CYAN, MAGENTA, YELLOW)):
        page.rect(third * index, 70, third + 1, 3, colour)

    # -- the week at a glance ------------------------------------------------
    y = _section(page, 96, 'The week at a glance')
    y = _tiles(page, summary, y + 10)

    # -- day by day ----------------------------------------------------------
    y = _section(page, y + 26, 'Day by day')
    y = _daily_chart(page, summary, y + 2)
    y = _daily_table(page, summary, y + 4)

    # -- where the money came from -------------------------------------------
    y = _section(page, y + 26, 'Sales and payments')
    services = [(label, amount, n) for label, amount, n in summary.by_service]
    y = max(
        _bars(page, MARGIN, y + 2, col_w, 'Quotes won, by service',
              'Value excl. GST, with the number of quotes', services,
              'No quotes accepted this week.', SERIES_1),
        _bars(page, second, y + 2, col_w, 'Payments received, by method',
              'Amount, with the number of payments', summary.by_method,
              'No payments recorded this week.', SERIES_2),
    )

    # -- money owed and the names behind the numbers -------------------------
    y = _section(page, y + 22, 'Money owed and worth a look')
    ageing_end = _ageing_bar(page, summary, MARGIN, y + 2, col_w)
    chase = [(invoice.client, f'{invoice.days_overdue} days', _money(invoice.balance))
             for invoice in summary.chase_up]
    chase_end = _table(page, second, y + 2, col_w, 'Largest overdue balances',
                       ('CLIENT', 'OVERDUE', 'BALANCE'), chase, 'Nothing overdue.')
    y = max(ageing_end, chase_end)
    wins = [(quote.contact_name or 'Guest', quote.quote_number, _money(quote.total))
            for quote in summary.top_wins]
    y = _table(page, MARGIN, y + 10, PAGE_WIDTH - 2 * MARGIN, 'Biggest wins this week',
               ('CLIENT', 'QUOTE', 'VALUE'), wins, 'No quotes accepted this week.')

    # -- footer --------------------------------------------------------------
    page.height = max(PAGE_HEIGHT, y + 56)
    footer = page.height - 30
    host = urlparse(settings.SITE_URL).netloc or settings.SITE_URL
    generated = summary.generated_at or timezone.localtime()
    page.line(MARGIN, footer, right, footer, GRID, 0.75)
    page.text(MARGIN, footer + 14, 'InkPro · Think Ink, Think Pro · Internal', size=7, color=SECONDARY)
    page.text(right, footer + 14, f'Generated {generated.day} {generated:%b %Y, %H:%M} · {host}',
              size=7, color=SECONDARY, align='right')
    return page


def render(summary):
    """``(pdf_bytes, png_bytes)`` for *summary*."""
    page = layout(summary)
    return render_pdf(page, title=f'InkPro weekly report: {summary.period}'), render_png(page)


# == sending ==================================================================

def active_recipients():
    from .models import WeeklySummaryRecipient

    return list(WeeklySummaryRecipient.objects.filter(is_active=True).values_list('email', flat=True))


def send_summary(week_start, recipients):
    """Build the report for the week starting *week_start* and email it to *recipients*."""
    from .emails import send_branded_email
    from .models import EmailTemplate

    summary = build_summary(week_start)
    pdf, png = render(summary)
    stem = summary.filename_stem
    inline = MIMEImage(png, 'png')
    inline.add_header('Content-ID', f'<{IMAGE_CID}>')
    inline.add_header('Content-Disposition', 'inline', filename=f'{stem}-preview.png')
    return send_branded_email(
        to=list(recipients),
        key=EmailTemplate.WEEKLY_SUMMARY,
        template='main/email/weekly_report.html',
        context={
            'report': summary,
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
        period=summary.period,
    )


def latest_week_start(schedule, now=None):
    """The Monday of the week the most recent send (or today's, if early) covers."""
    return schedule.week_for(schedule.latest_send_day(now))[0]


def purge_summary_history(now=None):
    """Delete weekly report history older than ``WeeklySummaryLog.KEEP_FOR``."""
    from .models import WeeklySummaryLog

    now = now or timezone.now()
    cutoff = now - WeeklySummaryLog.KEEP_FOR
    old = Q(claimed_at__lt=cutoff) | Q(claimed_at__isnull=True, week_start__lt=cutoff.date() - timedelta(days=7))
    deleted, _ = WeeklySummaryLog.objects.filter(old).delete()
    return deleted


def send_summary_if_due(now=None):
    """Send the weekly report that is due, unless it has gone out already.

    Returns the ``WeeklySummaryLog`` row when this call sent it, otherwise
    None. Safe to call as often as you like, from as many processes as you like.
    """
    from .models import WeeklySummaryLog, WeeklySummarySchedule

    now = now or timezone.now()
    purge_summary_history(now)
    schedule = WeeklySummarySchedule.load()
    day = schedule.due_day(now)
    if day is None:
        return None
    recipients = active_recipients()
    if not recipients:
        logger.info('Weekly report not sent: no active weekly report recipients in the admin.')
        return None

    week_start = schedule.week_for(day)[0]
    row, _ = WeeklySummaryLog.objects.get_or_create(week_start=week_start)
    if row.sent_at or row.attempts >= WeeklySummaryLog.MAX_ATTEMPTS:
        return None
    # Claim the week: the update only matches while nobody holds a live claim.
    claimed = (
        WeeklySummaryLog.objects.filter(pk=row.pk, sent_at__isnull=True, attempts=row.attempts)
        .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=now - CLAIM_TIMEOUT))
        .update(attempts=F('attempts') + 1, claimed_at=now)
    )
    if not claimed:
        return None

    row.refresh_from_db()
    try:
        send_summary(week_start, recipients)
    except Exception as exc:
        logger.exception('Weekly report for %s failed (attempt %s).', row, row.attempts)
        row.error = f'{type(exc).__name__}: {exc}'[:2000]
        row.save(update_fields=['error'])
        return None
    row.sent_at = timezone.now()
    row.recipients = '\n'.join(recipients)
    row.error = ''
    row.save(update_fields=['sent_at', 'recipients', 'error'])
    logger.info('Weekly report for %s sent to %s.', row, ', '.join(recipients))
    return row
