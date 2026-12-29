"""Transactional email for the quote and invoice flows.

Every message renders the same branded black/yellow HTML shell with a plain
text alternative. Copy for the opening and closing paragraphs comes from the
``EmailTemplate`` rows so the owner can reword them from the admin without a
deploy; hard-coded defaults are used when a template row is missing.
"""

import json
import logging
import urllib.request

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags

from .models import EmailTemplate, NotificationRecipient

logger = logging.getLogger(__name__)

DEFAULT_COPY = {
    EmailTemplate.QUOTE_RECEIVED: {
        'subject': 'We’ve received your quote request ({quote_number})',
        'intro': 'Thanks {name} — your request has landed with our team.',
        'outro': 'Think Ink. Think Pro.',
    },
    EmailTemplate.QUOTE_SENT: {
        'subject': 'Your InkPro quote {quote_number} is ready',
        'intro': 'Hi {name}, here is your quote from InkPro.',
        'outro': 'Questions? Just reply to this email.',
    },
    EmailTemplate.QUOTE_ACCEPTED: {
        'subject': 'Confirmed: your final InkPro quote {quote_number}',
        'intro': 'Thanks {name} — you’ve accepted quote {quote_number}. '
                 'Your final quote is attached for your records.',
        'outro': 'We’ll be in touch with timing. Questions? Just reply to this email.',
    },
    EmailTemplate.STAFF_QUOTE_RESPONSE: {
        'subject': 'Quote {quote_number} {decision} by {name}',
        'intro': '{name} has {decision} quote {quote_number}.',
        'outro': '',
    },
    EmailTemplate.STAFF_NEW_QUOTE: {
        'subject': 'New quote request: {quote_number}',
        'intro': 'A new quote request came in from {name}.',
        'outro': '',
    },
    EmailTemplate.MANAGER_APPROVAL_REQUEST: {
        'subject': 'Approval needed: quote {quote_number}',
        'intro': '{preparer} has put quote {quote_number} for {name} up for review. '
                 'It needs a manager’s approval before it can go to the customer.',
        'outro': '',
    },
    EmailTemplate.STAFF_QUOTE_APPROVED: {
        'subject': 'Approved: quote {quote_number}',
        'intro': '{approver} approved quote {quote_number} for {name}.',
        'outro': '',
    },
    EmailTemplate.QUOTE_RETURNED: {
        'subject': 'We can’t go ahead with quote {quote_number} as it stands',
        'intro': 'Hi {name}, our manager has reviewed quote {quote_number} and can’t approve it '
                 'as it stands. You can reply and send it back to us online.',
        'outro': 'Questions? Just reply to this email.',
    },
    EmailTemplate.STAFF_QUOTE_RETURNED: {
        'subject': 'Declined by manager: quote {quote_number}',
        'intro': '{manager} declined quote {quote_number} for {name}.',
        'outro': '',
    },
    EmailTemplate.STAFF_OVERDUE_DIGEST: {
        'subject': '{count} overdue invoice(s) — ${total} outstanding',
        'intro': 'Here’s today’s summary of unpaid invoices more than 30 days old.',
        'outro': '',
    },
    EmailTemplate.WEEKLY_REPORT: {
        'subject': 'InkPro {frequency} report: {period}',
        'intro': 'Here’s how {period} went. The full report is attached as a PDF and an image.',
        'outro': '',
    },
    EmailTemplate.WEEKLY_SUMMARY: {
        'subject': 'InkPro weekly report: {period}',
        'intro': 'Here’s the week from Monday to Saturday, {period}. The full report is '
                 'attached as a PDF and an image.',
        'outro': '',
    },
    EmailTemplate.PAYMENT_REMINDER: {
        'subject': 'Friendly reminder: invoice {invoice_no}',
        'intro': 'Hi {name}, invoice {invoice_no} is still showing as outstanding.',
        'outro': 'If you’ve already paid, please ignore this note.',
    },
}


def _copy(key, **context):
    """Resolve subject/intro/outro for *key*, preferring the database row."""
    template = EmailTemplate.objects.filter(key=key, is_active=True).first()
    if template:
        return template.render(**context)
    defaults = DEFAULT_COPY.get(key, {'subject': 'InkPro', 'intro': '', 'outro': ''})
    out = {}
    for field, value in defaults.items():
        try:
            out[field] = value.format(**context)
        except (KeyError, IndexError):
            out[field] = value
    return out


def send_branded_email(*, to, key, template, context, attachments=None, from_email=None,
                       **copy_context):
    """Render and send one branded message. Returns True when it went out.

    *attachments* holds ``(filename, bytes, mimetype)`` tuples or ready-made
    MIME parts, such as an inline image the body refers to by ``cid:``.
    *from_email* defaults to ``DEFAULT_FROM_EMAIL``.
    """
    recipients = [address for address in (to if isinstance(to, (list, tuple)) else [to]) if address]
    if not recipients:
        logger.warning('Skipping %s email: no recipient address.', key)
        return False

    from .context_processors import LOGO_ON_DARK, absolute_logo_url

    copy = _copy(key, **copy_context)
    html = render_to_string(
        template,
        {
            **context,
            'copy': copy,
            'SITE_URL': settings.SITE_URL,
            # Mail clients need an absolute URL; a relative one silently breaks.
            # The email header is black, so it needs the on-dark variant.
            'LOGO_URL': absolute_logo_url(LOGO_ON_DARK),
        },
    )
    message = EmailMultiAlternatives(
        subject=copy['subject'],
        body=strip_tags(html.replace('</p>', '</p>\n')),
        from_email=from_email or settings.DEFAULT_FROM_EMAIL,
        to=recipients,
    )
    if from_email:
        # Under Microsoft Graph, send from this mailbox rather than MS_GRAPH_SENDER.
        from .graph_mail import address_only

        message.graph_mailbox = address_only(from_email)
    message.attach_alternative(html, 'text/html')
    for attachment in attachments or []:
        if isinstance(attachment, tuple):
            message.attach(*attachment)
        else:
            message.attach(attachment)
    message.send(fail_silently=False)
    return True


def with_extra_recipients(alert, usual):
    """*usual* plus everyone the admin lists for *alert*, each address once."""
    return _unique([*usual, *NotificationRecipient.emails_for(alert)])


def _unique(addresses):
    """Each address once, whatever its capitals, in the order given."""
    unique = {}
    for address in addresses:
        unique.setdefault(address.lower(), address)
    return list(unique.values())


# -- quote flow --------------------------------------------------------------
def send_quote_received(quote):
    """Acknowledge a freshly submitted request to the customer."""
    return send_branded_email(
        to=quote.contact_email,
        key=EmailTemplate.QUOTE_RECEIVED,
        template='main/email/quote_received.html',
        context={'quote': quote},
        name=quote.contact_name or 'there',
        quote_number=quote.quote_number,
    )


def notify_staff_new_quote(quote):
    """Tell the team a request is waiting, by email and optionally Slack."""
    staff_url = f"{settings.SITE_URL}{reverse('staff_quote_detail', args=[quote.pk])}"
    sent = send_branded_email(
        to=with_extra_recipients(EmailTemplate.STAFF_NEW_QUOTE, settings.STAFF_NOTIFY_EMAILS),
        key=EmailTemplate.STAFF_NEW_QUOTE,
        template='main/email/staff_new_quote.html',
        context={'quote': quote, 'staff_url': staff_url},
        name=quote.contact_name or 'a guest',
        quote_number=quote.quote_number,
    )
    post_to_slack(
        f'*New quote request* {quote.quote_number} from '
        f'{quote.contact_name or "a guest"} — ${quote.total:,.2f}\n{staff_url}'
    )
    return sent


def send_quote_to_customer(quote, request=None):
    """Email the approved quote with its PDF and one-click accept/decline links."""
    from .pdf import render_quote_pdf

    from django.utils import timezone

    filename, content, mimetype = render_quote_pdf(quote, request=request)
    public_url = quote.public_url()
    sent = send_branded_email(
        to=quote.contact_email,
        key=EmailTemplate.QUOTE_SENT,
        template='main/email/quote_sent.html',
        context={
            'quote': quote,
            'items': quote.items.all(),
            'public_url': public_url,
            'accept_url': f'{public_url}?action=accept',
            'decline_url': f'{public_url}?action=decline',
        },
        attachments=[(filename, content, mimetype)],
        name=quote.contact_name or 'there',
        quote_number=quote.quote_number,
    )
    if sent:
        quote.emailed_at = timezone.now()
        quote.save(update_fields=['emailed_at'])
    return sent


def send_quote_accepted(quote):
    """Confirm an acceptance to the customer with the final quote attached.

    The PDF is rendered afresh, so it carries the Accepted stamp, and replaces
    the stored copy so the "Download a copy" link serves the final version too.
    """
    from .pdf import attach_pdf_to_quote

    filename, content, mimetype = attach_pdf_to_quote(quote)
    return send_branded_email(
        to=quote.contact_email,
        key=EmailTemplate.QUOTE_ACCEPTED,
        template='main/email/quote_accepted.html',
        context={'quote': quote, 'items': quote.items.all(), 'public_url': quote.public_url()},
        attachments=[(filename, content, mimetype)],
        name=quote.contact_name or 'there',
        quote_number=quote.quote_number,
    )


def notify_staff_quote_response(quote):
    """Tell the office and the manager the customer's answer, by email and Slack."""
    accepted = quote.status == quote.ACCEPTED
    decision = 'accepted' if accepted else 'declined'
    staff_url = f"{settings.SITE_URL}{reverse('staff_quote_detail', args=[quote.pk])}"
    sent = send_branded_email(
        to=with_extra_recipients(
            EmailTemplate.STAFF_QUOTE_RESPONSE,
            [*settings.STAFF_NOTIFY_EMAILS, *settings.QUOTE_MANAGER_EMAILS],
        ),
        key=EmailTemplate.STAFF_QUOTE_RESPONSE,
        template='main/email/staff_quote_response.html',
        context={'quote': quote, 'accepted': accepted, 'staff_url': staff_url},
        name=quote.contact_name or 'The customer',
        quote_number=quote.quote_number,
        decision=decision,
    )
    post_to_slack(
        f'✅ Quote {quote.quote_number} accepted — ${quote.total:,.2f}\n{staff_url}'
        if accepted
        else f'Quote {quote.quote_number} was declined.\n{staff_url}'
    )
    return sent


def _person(user, fallback):
    if user is None:
        return fallback
    return user.get_full_name() or user.get_username()


def notify_managers_approval_request(quote):
    """Tell every manager a quote is waiting for their approval, by email and Slack.

    Goes to QUOTE_MANAGER_EMAILS first, then everyone else who can approve.
    Whoever put the quote into review is left off, so a manager writing their
    own quote is not alerted about it. With no manager email on file the alert
    falls back to the office inbox rather than going nowhere. Notification
    recipients set in the admin asked for these alerts, so they always get them.
    """
    from .permissions import manager_emails

    # A submitted quote comes from the customer, even if staff worked on it
    # before it was returned to them.
    preparer = None if quote.status == quote.SUBMITTED else quote.reviewed_by
    staff_url = f"{settings.SITE_URL}{reverse('staff_quote_detail', args=[quote.pk])}"
    everyone = _unique([*settings.QUOTE_MANAGER_EMAILS, *manager_emails()])
    own = preparer.email.lower() if preparer else None
    recipients = [address for address in everyone if address.lower() != own]
    if not everyone:
        recipients = list(settings.STAFF_NOTIFY_EMAILS)
    sent = send_branded_email(
        to=with_extra_recipients(EmailTemplate.MANAGER_APPROVAL_REQUEST, recipients),
        key=EmailTemplate.MANAGER_APPROVAL_REQUEST,
        template='main/email/manager_approval_request.html',
        context={'quote': quote, 'staff_url': staff_url, 'preparer': preparer},
        name=quote.contact_name or 'a guest',
        quote_number=quote.quote_number,
        preparer=_person(preparer, 'A customer'),
    )
    post_to_slack(
        f'*Approval needed* {quote.quote_number} for {quote.contact_name or "a guest"} — '
        f'${quote.total:,.2f}, from {_person(preparer, "the customer")}\n{staff_url}'
    )
    return sent


def notify_staff_quote_approved(quote, preparer, sent_to_customer):
    """Tell whoever prepared a quote, and the notification recipients, it was approved.

    A manager approving their own quote is not told about it as its preparer.
    """
    approver = quote.approved_by
    usual = [preparer.email] if preparer and preparer.email and preparer != approver else []
    recipients = with_extra_recipients(EmailTemplate.STAFF_QUOTE_APPROVED, usual)
    if not recipients:
        return False
    staff_url = f"{settings.SITE_URL}{reverse('staff_quote_detail', args=[quote.pk])}"
    return send_branded_email(
        to=recipients,
        key=EmailTemplate.STAFF_QUOTE_APPROVED,
        template='main/email/staff_quote_approved.html',
        context={'quote': quote, 'staff_url': staff_url, 'sent_to_customer': sent_to_customer},
        name=quote.contact_name or 'a guest',
        quote_number=quote.quote_number,
        approver=_person(approver, 'A manager'),
    )


def send_quote_returned(quote):
    """Tell the customer a manager declined their quote, why, and how to reply."""
    return send_branded_email(
        to=quote.contact_email,
        key=EmailTemplate.QUOTE_RETURNED,
        template='main/email/quote_returned.html',
        context={'quote': quote, 'items': quote.items.all(), 'public_url': quote.public_url()},
        name=quote.contact_name or 'there',
        quote_number=quote.quote_number,
    )


def notify_staff_quote_returned(quote, manager, sent_to_customer):
    """Tell the office, whoever prepared the quote and the notification
    recipients that a manager declined it. The manager is not told of their
    own decision."""
    preparer = quote.reviewed_by
    usual = list(settings.STAFF_NOTIFY_EMAILS)
    if preparer and preparer.email and preparer != manager:
        usual.append(preparer.email)
    staff_url = f"{settings.SITE_URL}{reverse('staff_quote_detail', args=[quote.pk])}"
    sent = send_branded_email(
        to=with_extra_recipients(EmailTemplate.STAFF_QUOTE_RETURNED, usual),
        key=EmailTemplate.STAFF_QUOTE_RETURNED,
        template='main/email/staff_quote_returned.html',
        context={'quote': quote, 'staff_url': staff_url, 'sent_to_customer': sent_to_customer},
        name=quote.contact_name or 'a guest',
        quote_number=quote.quote_number,
        manager=_person(manager, 'A manager'),
    )
    post_to_slack(f'Quote {quote.quote_number} was declined by a manager.\n{staff_url}')
    return sent


def send_payment_reminder(invoice):
    """Email the client about an unpaid balance, and record that we did."""
    from django.utils import timezone

    sent = send_branded_email(
        to=invoice.contact_email,
        key=EmailTemplate.PAYMENT_REMINDER,
        template='main/email/payment_reminder.html',
        context={'invoice': invoice},
        name=invoice.client,
        invoice_no=invoice.invoice_no or '(no number)',
    )
    if sent:
        invoice.reminder_sent_at = timezone.now()
        invoice.save(update_fields=['reminder_sent_at'])
    return sent


def notify_staff_overdue(overdue, reminded):
    """One summary for the office: what is overdue, and who could not be reminded."""
    if not overdue:
        return False
    unreachable = [invoice for invoice in overdue if not invoice.contact_email]
    total = sum((invoice.balance for invoice in overdue), 0)
    return send_branded_email(
        to=with_extra_recipients(EmailTemplate.STAFF_OVERDUE_DIGEST, settings.STAFF_NOTIFY_EMAILS),
        key=EmailTemplate.STAFF_OVERDUE_DIGEST,
        template='main/email/staff_overdue_digest.html',
        context={
            'overdue': overdue,
            'reminded': reminded,
            'unreachable': unreachable,
            'total': total,
            'register_url': f"{settings.SITE_URL}{reverse('staff_register')}?overdue=1",
        },
        count=len(overdue),
        total=f'{total:,.2f}',
    )


def post_to_slack(text):
    """Best-effort Slack ping; never lets a webhook failure break a request."""
    url = settings.SLACK_WEBHOOK_URL
    if not url:
        return False
    try:
        request = urllib.request.Request(
            url,
            data=json.dumps({'text': text}).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
        )
        urllib.request.urlopen(request, timeout=5).read()
        return True
    except Exception:
        logger.exception('Slack notification failed.')
        return False
