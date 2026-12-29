"""Staff portal: quote review inbox, the approve-and-send flow and the register."""

import csv
import io
from datetime import timedelta
from urllib.parse import quote as quote_url

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, Sum, Value, When
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import (
    InvoiceForm,
    PaymentForm,
    StaffManualLineFormSet,
    StaffManualQuoteForm,
    StaffQuoteForm,
    StaffQuoteItemAddForm,
    StaffQuoteItemFormSet,
)
from .models import Invoice, InvalidTransition, Payment, Quote, QuoteItem, ServiceCategory
from .pdf import attach_pdf_to_quote
from .permissions import is_manager, staff_required
from .signals import new_request_alert_suppressed
from .tasks import (
    notify_staff_quote_approved_task,
    notify_staff_quote_returned_task,
    run_task,
    send_quote_returned_task,
    send_quote_to_customer_task,
)
from .views import create_invoice_for_quote

#: Moves only a manager may make: approving or declining a quote, and sending one out.
MANAGER_ONLY = {Quote.APPROVED, Quote.SENT, Quote.RETURNED, 'APPROVE_AND_SEND', 'EMAIL_QUOTE'}

#: Columns of the register, in the spreadsheet's own order.
REGISTER_COLUMNS = [
    ('date', 'Date'),
    ('client', 'Client'),
    ('job_details', 'Recharge / Job Details'),
    ('qty', 'Qty'),
    ('invoice_no', 'Invoice No.'),
    ('invoice_amount', 'Invoice Amount'),
    ('receipt_no', 'Receipt No.'),
    ('amount_received', 'Amount Received'),
    ('balance', 'Balance'),
    ('payment_status', 'Payment Status'),
    ('payment_method', 'Payment Method'),
    ('notes', 'Notes'),
]


@staff_required
def dashboard(request):
    """Staff home — KPI cards plus the Chart.js canvases fed by the API."""
    money = Invoice.objects.aggregate(
        invoiced=Sum('invoice_amount'), received=Sum('amount_received'), outstanding=Sum('balance')
    )
    status_counts = {
        row['payment_status']: row['n']
        for row in Invoice.objects.values('payment_status').annotate(n=Count('id'))
    }
    return render(
        request,
        'main/staff/dashboard.html',
        {
            'kpi': {
                'invoiced': money['invoiced'] or 0,
                'received': money['received'] or 0,
                'outstanding': money['outstanding'] or 0,
                'paid_count': status_counts.get(Invoice.PAID, 0),
                'unpaid_count': status_counts.get(Invoice.NOT_PAID, 0)
                + status_counts.get(Invoice.TBC, 0)
                + status_counts.get(Invoice.PARTIAL, 0),
            },
            'awaiting': Quote.objects.awaiting_staff().count(),
            'recent_quotes': Quote.objects.exclude(status=Quote.DRAFT)[:8],
            'recent_payments': Invoice.objects.filter(amount_received__gt=0).order_by('-pk')[:6],
            'overdue': [i for i in Invoice.objects.exclude(payment_status=Invoice.PAID)[:50] if i.is_overdue][:6],
        },
    )


#: Kanban columns, left to right. Accepted and declined sit at the end so the
#: team can see answers come in and reopen a quote for a revised send.
#: "With customer" holds everything waiting on them: quotes sent for their
#: answer and ones a manager declined, each card saying which.
BOARD_COLUMNS = [
    (Quote.SUBMITTED, 'Submitted', [Quote.SUBMITTED]),
    (Quote.IN_REVIEW, 'In review', [Quote.IN_REVIEW, Quote.REVISED]),
    (Quote.SENT, 'With customer', [Quote.SENT, Quote.APPROVED, Quote.RETURNED]),
    (Quote.ACCEPTED, 'Accepted', [Quote.ACCEPTED]),
    (Quote.DECLINED, 'Declined', [Quote.DECLINED]),
]

#: Board columns that page through their quotes, this many at a time. The
#: rest show their latest quotes, capped at BOARD_COLUMN_CAP.
PAGED_COLUMNS = {Quote.IN_REVIEW, Quote.SENT, Quote.ACCEPTED}
BOARD_PAGE_SIZE = 5
BOARD_COLUMN_CAP = 25


def _board_column(request, key, label, statuses):
    """One kanban column, newest quote first; paged if it is in PAGED_COLUMNS."""
    queryset = (
        Quote.objects.filter(status__in=statuses)
        .select_related('customer', 'approved_by')
        .order_by('-created_at', '-pk')
    )
    column = {'key': key, 'label': label, 'page': None}
    if key not in PAGED_COLUMNS:
        column['quotes'] = list(queryset[:BOARD_COLUMN_CAP])
        column['count'] = len(column['quotes'])
        return column

    param = f'page_{key.lower()}'
    page = Paginator(queryset, BOARD_PAGE_SIZE).get_page(request.GET.get(param))

    def url_for(number):
        query = request.GET.copy()
        query[param] = number
        return f'?{query.urlencode()}#column-{key.lower()}'

    column.update(
        quotes=list(page.object_list),
        count=page.paginator.count,
        page=page,
        prev_url=url_for(page.previous_page_number()) if page.has_previous() else None,
        next_url=url_for(page.next_page_number()) if page.has_next() else None,
    )
    return column


@staff_required
def quote_inbox(request):
    """Filterable list / kanban of everything in the pipeline."""
    status = request.GET.get('status', '')
    search = request.GET.get('q', '').strip()
    quotes = Quote.objects.exclude(status=Quote.DRAFT).select_related(
        'customer', 'reviewed_by', 'approved_by'
    )
    if status:
        quotes = quotes.filter(status=status)
    if search:
        quotes = quotes.filter(
            Q(quote_number__icontains=search)
            | Q(guest_name__icontains=search)
            | Q(guest_email__icontains=search)
            | Q(customer__company_name__icontains=search)
        )

    board = [
        _board_column(request, key, label, statuses) for key, label, statuses in BOARD_COLUMNS
    ]
    return render(
        request,
        'main/staff/quote_inbox.html',
        {
            'quotes': quotes[:200],
            'board': board,
            'status': status,
            'search': search,
            'statuses': Quote.STATUS_CHOICES,
            'view_mode': request.GET.get('view', 'board'),
        },
    )


@staff_required
def quote_detail(request, pk):
    """Review screen — edit lines and money, then approve and send."""
    quote = get_object_or_404(Quote.objects.select_related('customer'), pk=pk)
    item_queryset = quote.items.all()
    form = StaffQuoteForm(instance=quote)
    formset = StaffQuoteItemFormSet(queryset=item_queryset)
    add_form = StaffQuoteItemAddForm()

    if request.method == 'POST' and 'save_quote' in request.POST:
        if not quote.is_editable_by_staff:
            messages.error(request, 'A draft quote belongs to the customer until they submit it.')
            return redirect('staff_quote_detail', pk=pk)
        reopening = quote.edit_reopens

        form = StaffQuoteForm(request.POST, instance=quote)
        formset = StaffQuoteItemFormSet(request.POST, queryset=item_queryset)
        if form.is_valid() and formset.is_valid():
            # Fixing the client's contact details is not a new version of the
            # quote, so it does not reopen one the customer already has.
            changed = formset.has_changed() or any(
                name not in StaffQuoteForm.CLIENT_FIELDS for name in form.changed_data
            )
            reopening = reopening and changed
            # Nor does it put one a manager declined up for approval again.
            retrying = quote.status == Quote.RETURNED and changed
            form.save()
            for item in formset.save(commit=False):
                item.quote = quote
                item.save()
            for item in formset.deleted_objects:
                item.delete()
            quote.refresh_from_db()
            quote.recalculate()
            voids_approval = _voids_approval(request, quote)
            if quote.status == Quote.SUBMITTED or reopening or retrying or voids_approval:
                quote.transition_to(Quote.IN_REVIEW, user=request.user)
            if voids_approval or retrying:
                messages.success(request, 'Quote updated and sent back to a manager for approval.')
            elif reopening:
                messages.success(
                    request,
                    f'Saved as revision {quote.revision}. The customer’s link is paused '
                    'until you send the revised quote.',
                )
            else:
                messages.success(request, 'Quote updated.')
            return redirect('staff_quote_detail', pk=pk)
        messages.error(request, 'Please fix the highlighted fields.')

    can_approve = is_manager(request.user)
    return render(
        request,
        'main/staff/quote_detail.html',
        {
            'quote': quote,
            'form': form,
            'formset': formset,
            'add_form': add_form,
            'items': item_queryset,
            'can_approve': can_approve,
            # Templates cannot call can_transition_to() with an argument, so the
            # legal next steps are resolved here.
            'allowed_transitions': [
                (value, label)
                for value, label in Quote.STATUS_CHOICES
                if value in Quote.ALLOWED_TRANSITIONS.get(quote.status, set())
                # Approving and declining have buttons of their own.
                and value not in MANAGER_ONLY
            ],
        },
    )


def _voids_approval(request, quote):
    """A non-manager changing an approved (not yet sent) quote undoes the approval.

    The manager signed off the old figures, so the changed quote goes back to
    review for a fresh approval rather than going out on the old one.
    """
    return quote.status == Quote.APPROVED and not is_manager(request.user)


@staff_required
def quote_new(request):
    """Write a quote by hand — for jobs taken in person, by phone or by email.

    The quote lands in review rather than going straight out, and managers are
    alerted that it is waiting for their approval. Only a manager can approve
    and send it.

    ``mode=quick`` takes just a description, quantity and GST-inclusive total
    per line, for a fast price with no sizes or rates.
    """
    quick = (request.POST or request.GET).get('mode') == 'quick'
    form = StaffManualQuoteForm(request.POST or None)
    formset = StaffManualLineFormSet(
        request.POST or None,
        queryset=QuoteItem.objects.none(),
        prefix='lines',
        form_kwargs={'quick': quick},
    )
    if request.method == 'POST':
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                quote = form.save(commit=False)
                quote.status = Quote.SUBMITTED
                quote.submitted_at = timezone.now()
                # Staff wrote it, so it is not a new request to alert staff to;
                # the move into review below alerts the managers instead.
                with new_request_alert_suppressed():
                    quote.save()
                custom = None
                for order, item in enumerate(formset.save(commit=False)):
                    if item.category_id is None:
                        custom = custom or _custom_work_category()
                        item.category = custom
                    item.quote = quote
                    item.added_by_staff = True
                    item.display_order = order
                    item.save()
                quote.recalculate()
                quote.transition_to(Quote.IN_REVIEW, user=request.user)
            if is_manager(request.user):
                messages.success(
                    request, f'Quote {quote.quote_number} created. Preview the PDF, then approve and send.'
                )
            else:
                messages.success(
                    request,
                    f'Quote {quote.quote_number} created and sent to a manager for approval. '
                    'You’ll get an email once it’s approved.',
                )
            return redirect('staff_quote_detail', pk=quote.pk)
        messages.error(request, 'Please fix the highlighted fields.')

    return render(
        request, 'main/staff/quote_new.html', {'form': form, 'formset': formset, 'quick': quick}
    )


def _custom_work_category():
    """Category for hand-written lines that fit no catalogue service.

    Inactive, so it never appears on the public site or in the wizard.
    """
    category, _ = ServiceCategory.objects.get_or_create(
        slug='custom-work', defaults={'name': 'Custom work', 'is_active': False}
    )
    return category


@staff_required
@require_POST
def quote_add_item(request, pk):
    quote = get_object_or_404(Quote, pk=pk)
    form = StaffQuoteItemAddForm(request.POST)
    if form.is_valid():
        item = form.save(commit=False)
        item.quote = quote
        item.added_by_staff = True
        item.display_order = quote.items.count()
        item.save()
        quote.recalculate()
        if _voids_approval(request, quote) or quote.status == Quote.RETURNED:
            quote.transition_to(Quote.IN_REVIEW, user=request.user)
            messages.success(request, 'Line added and the quote sent back to a manager for approval.')
        elif quote.edit_reopens:
            quote.transition_to(Quote.IN_REVIEW, user=request.user)
            messages.success(
                request, f'Line added — saved as revision {quote.revision}. Send it when ready.'
            )
        else:
            messages.success(request, 'Line added.')
    else:
        messages.error(request, 'Could not add that line.')
    return redirect('staff_quote_detail', pk=pk)


@staff_required
@require_POST
def quote_transition(request, pk):
    """Move a quote along the workflow, or approve-and-send in one click."""
    quote = get_object_or_404(Quote, pk=pk)
    target = request.POST.get('status')

    if target in MANAGER_ONLY and not is_manager(request.user):
        messages.error(request, 'Only a manager can approve, decline or send a quote.')
        return redirect('staff_quote_detail', pk=pk)

    if target == 'APPROVE_AND_SEND':
        return _approve_and_send(request, quote)
    if target == Quote.RETURNED:
        return _return_to_customer(request, quote)
    if target == 'EMAIL_QUOTE':
        return _email_quote(request, quote)

    preparer = quote.reviewed_by
    try:
        quote.transition_to(target, user=request.user)
    except InvalidTransition as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f'Moved to {quote.get_status_display()}.')
        if target == Quote.ACCEPTED:
            create_invoice_for_quote(quote)
        if target == Quote.APPROVED:
            _alert_preparer(quote, preparer, sent_to_customer=False)
    return redirect('staff_quote_detail', pk=pk)


def _alert_preparer(quote, preparer, *, sent_to_customer):
    """Email the staff member who put the quote up for review that it was approved."""
    run_task(
        notify_staff_quote_approved_task,
        quote.pk,
        preparer.pk if preparer else None,
        sent_to_customer,
    )


def _approve_and_send(request, quote):
    """Approve the quote and send it to the customer, who then accepts or declines.

    The quote passes through Approved (stamping who approved it) and lands on
    Sent. The customer is emailed the PDF with accept and decline buttons;
    their accepting it is what opens the register entry.

    With no client email the quote is still approved, so its PDF and customer
    link can be shared by hand; it shows as Unsent until emailed.
    """
    # Approving stamps reviewed_by with the manager, so note who prepared it first.
    preparer = quote.reviewed_by
    was_approved = quote.status == Quote.APPROVED
    if quote.status == Quote.SENT:  # a double click must not email them twice
        messages.info(request, f'Quote {quote.quote_number} is already with the customer.')
        return redirect('staff_quote_detail', pk=quote.pk)
    quote.recalculate()
    try:
        if not was_approved:
            quote.transition_to(Quote.APPROVED, user=request.user)
        quote.transition_to(Quote.SENT, user=request.user)
    except InvalidTransition as exc:
        messages.error(request, str(exc))
        return redirect('staff_quote_detail', pk=quote.pk)

    try:
        attach_pdf_to_quote(quote, request=request)
    except Exception:
        messages.warning(request, 'Quote approved, but the PDF could not be stored on the record.')

    emailed = bool(quote.contact_email) and bool(run_task(send_quote_to_customer_task, quote.pk))
    if not was_approved:
        _alert_preparer(quote, preparer, sent_to_customer=emailed)
    label = f'Quote {quote.quote_number}'
    if quote.revision:
        label = f'Revision {quote.revision} of {quote.quote_number}'
    if emailed:
        messages.success(
            request, f'{label} approved and emailed to {quote.contact_email} to accept or decline.'
        )
    elif quote.contact_email:
        messages.error(
            request,
            f'{label} approved, but the email to {quote.contact_email} failed. Use “Email quote” to try again.',
        )
    else:
        messages.warning(
            request,
            f'{label} approved, but not emailed: there is no client email, so it shows '
            'as Unsent. Share the customer link yourself, or add an email and use “Email quote”.',
        )
    return redirect('staff_quote_detail', pk=quote.pk)


def _return_to_customer(request, quote):
    """A manager declines the quote: it goes back to the customer with the reason."""
    reason = request.POST.get('reason', '').strip()
    if quote.status == Quote.RETURNED:  # a double click must not email them twice
        messages.info(request, f'Quote {quote.quote_number} is already back with the customer.')
        return redirect('staff_quote_detail', pk=quote.pk)
    if not reason:
        messages.error(request, 'Say why you’re declining it. The customer is sent your reason.')
        return redirect('staff_quote_detail', pk=quote.pk)
    try:
        with transaction.atomic():
            quote.transition_to(Quote.RETURNED, user=request.user)
            quote.return_reason = reason
            quote.save(update_fields=['return_reason', 'updated_at'])
    except InvalidTransition as exc:
        messages.error(request, str(exc))
        return redirect('staff_quote_detail', pk=quote.pk)

    emailed = bool(quote.contact_email) and bool(run_task(send_quote_returned_task, quote.pk))
    run_task(notify_staff_quote_returned_task, quote.pk, request.user.pk, emailed)
    if emailed:
        messages.success(
            request, f'Quote {quote.quote_number} declined and sent back to {quote.contact_email} with your reason.'
        )
    else:
        problem = 'the email to them failed' if quote.contact_email else 'there is no client email'
        messages.warning(
            request,
            f'Quote {quote.quote_number} declined, but {problem}. Share the customer link with them yourself.',
        )
    return redirect('staff_quote_detail', pk=quote.pk)


def _email_quote(request, quote):
    """Email a quote that was approved without a client address on file."""
    if quote.status not in (Quote.SENT, Quote.ACCEPTED):
        messages.error(request, 'Only an approved quote can be emailed.')
    elif not quote.contact_email:
        messages.error(request, 'Add the client’s email first.')
    else:
        run_task(send_quote_to_customer_task, quote.pk)
        messages.success(request, f'Quote {quote.quote_number} emailed to {quote.contact_email}.')
    return redirect('staff_quote_detail', pk=quote.pk)


@staff_required
@require_POST
def quote_delete(request, pk):
    """Delete a quote, its lines and its files. Register entries are kept.

    An accepted quote has usually opened a register entry; the money record
    must outlive the quote, so the entry stays (Invoice.quote is SET_NULL) and
    the staff member is told so.
    """
    quote = get_object_or_404(Quote, pk=pk)
    number = quote.quote_number
    kept = quote.invoices.count()
    files = [quote.pdf_file] + [item.artwork for item in quote.items.all()]
    quote.delete()
    for stored in files:
        if stored:
            try:
                stored.delete(save=False)
            except Exception:  # a missing file must not undo the delete
                pass
    message = f'Quote {number} deleted.'
    if kept:
        message += f' Its register entr{"y was" if kept == 1 else "ies were"} kept.'
    messages.success(request, message)
    return redirect('staff_quote_inbox')


@staff_required
def quote_pdf(request, pk):
    """Stream the quote document: inline to preview, or ``?download=1`` to save it.

    Any staff member can preview; only a manager can download, so a quote
    cannot leave the building as a file before a manager has approved it.
    """
    from .pdf import render_quote_pdf

    if request.GET.get('download') and not is_manager(request.user):
        raise PermissionDenied('Only a manager can download quote PDFs.')
    quote = get_object_or_404(Quote, pk=pk)
    filename, content, mimetype = render_quote_pdf(quote, request=request)
    response = HttpResponse(content, content_type=mimetype)
    disposition = 'attachment' if request.GET.get('download') else 'inline'
    response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
    return response


# --- finance register -------------------------------------------------------
#: Register order, top to bottom: what still needs chasing comes first.
PAYMENT_ORDER = [Invoice.NOT_PAID, Invoice.PARTIAL, Invoice.TBC, Invoice.PAID]


@staff_required
def register(request):
    """The Recharge Register: search, filter, inline edit and export."""
    # Money still owed first, settled last; newest first within each group.
    invoices = Invoice.objects.select_related('customer', 'quote').annotate(
        payment_rank=Case(
            *[When(payment_status=status, then=Value(rank)) for rank, status in enumerate(PAYMENT_ORDER)],
            default=Value(len(PAYMENT_ORDER)),
            output_field=IntegerField(),
        )
    ).order_by('payment_rank', '-date', '-pk')
    search = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    method = request.GET.get('method', '')
    overdue_only = request.GET.get('overdue') == '1'
    no_email_only = request.GET.get('no_email') == '1'

    if search:
        invoices = invoices.filter(
            Q(invoice_no__icontains=search)
            | Q(client_name__icontains=search)
            | Q(customer__company_name__icontains=search)
            | Q(job_details__icontains=search)
            | Q(receipt_no__icontains=search)
        )
    if status:
        invoices = invoices.filter(payment_status=status)
    if method:
        invoices = invoices.filter(payment_method=method)
    if overdue_only:
        invoices = invoices.filter(_overdue_q())
    if no_email_only:
        invoices = invoices.filter(_unpaid_q()).filter(_no_email_q())

    if request.GET.get('export') == 'csv':
        return _export_csv(invoices)

    totals = invoices.aggregate(
        invoiced=Sum('invoice_amount'), received=Sum('amount_received'), balance=Sum('balance')
    )
    return render(
        request,
        'main/staff/register.html',
        {
            'invoices': invoices[:500],
            'totals': totals,
            'search': search,
            'status': status,
            'method': method,
            'statuses': Invoice.PAYMENT_STATUS_CHOICES,
            'methods': Invoice.PAYMENT_METHOD_CHOICES,
            'columns': REGISTER_COLUMNS,
            'count': invoices.count(),
            'overdue_only': overdue_only,
            'no_email_only': no_email_only,
            'alerts': _register_alerts(),
        },
    )


def _unpaid_q():
    return ~Q(payment_status__in=[Invoice.PAID, Invoice.TBC]) & Q(balance__gt=0)


def _overdue_q():
    """Database form of Invoice.is_overdue, for filtering and counting."""
    cutoff = timezone.localdate() - timedelta(days=Invoice.PAYMENT_TERMS_DAYS)
    return _unpaid_q() & Q(date__lt=cutoff)


def _no_email_q():
    """Database form of "Invoice.contact_email is empty"."""
    customer_has_none = Q(customer__email='') & (
        Q(customer__user__isnull=True) | Q(customer__user__email='')
    )
    return Q(client_email='') & (Q(customer__isnull=True) | customer_has_none)


def _register_alerts():
    """The figures behind the alert strip at the top of the register."""
    overdue = Invoice.objects.filter(_overdue_q()).select_related('customer__user')
    overdue_list = list(overdue)
    return {
        'overdue_count': len(overdue_list),
        'overdue_total': sum((i.balance for i in overdue_list), 0),
        'reminders_due': sum(1 for i in overdue_list if i.reminder_due),
        'no_email_count': Invoice.objects.filter(_unpaid_q()).filter(_no_email_q()).count(),
    }


def _export_csv(invoices):
    response = HttpResponse(content_type='text/csv')
    stamp = timezone.localdate().isoformat()
    response['Content-Disposition'] = f'attachment; filename="inkpro-register-{stamp}.csv"'
    writer = csv.writer(response)
    # Email is last so the file round-trips through "Import CSV" losslessly.
    writer.writerow([label for _, label in REGISTER_COLUMNS] + ['Email'])
    for invoice in invoices:
        writer.writerow(
            [
                invoice.date.isoformat() if invoice.date else '',
                invoice.client,
                invoice.job_details,
                invoice.qty,
                invoice.invoice_no,
                invoice.invoice_amount,
                invoice.receipt_no,
                invoice.amount_received,
                invoice.balance,
                invoice.get_payment_status_display(),
                invoice.get_payment_method_display(),
                invoice.notes,
                invoice.contact_email,
            ]
        )
    return response


def _back_to_register(request):
    """Where to go after working on an entry: the register page it was opened
    from (keeping its filters and search), else the plain register."""
    target = request.POST.get('next') or request.GET.get('next') or ''
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return reverse('staff_register')


@staff_required
def invoice_edit(request, pk=None):
    """One register entry: edit every field, record payments, see its history."""
    invoice = get_object_or_404(
        Invoice.objects.select_related('customer', 'quote'), pk=pk
    ) if pk else None
    form = InvoiceForm(request.POST or None, instance=invoice)
    if request.method == 'POST' and form.is_valid():
        saved = form.save()
        messages.success(request, f'Saved {saved.invoice_no or "the entry for " + saved.client}.')
        return redirect(_back_to_register(request))
    return render(
        request,
        'main/staff/invoice_form.html',
        {
            'form': form,
            'invoice': invoice,
            'payment_form': PaymentForm(invoice=invoice) if invoice else None,
            'payments': invoice.payments.select_related('recorded_by') if invoice else [],
            'back_url': _back_to_register(request),
        },
    )


@staff_required
@require_POST
def invoice_add_payment(request, pk):
    """Record a payment against an entry; it adds to the amount received."""
    invoice = get_object_or_404(Invoice, pk=pk)
    form = PaymentForm(request.POST, invoice=invoice)
    if form.is_valid():
        payment = form.save(commit=False)
        payment.invoice = invoice
        payment.recorded_by = request.user
        invoice = payment.record()
        if invoice.balance <= 0:
            messages.success(request, f'Payment of ${payment.amount:,.2f} recorded. The entry is paid in full.')
        else:
            messages.success(
                request,
                f'Payment of ${payment.amount:,.2f} recorded. ${invoice.balance:,.2f} still owing.',
            )
        return redirect(f"{reverse('staff_invoice_edit', args=[pk])}?next={quote_url(_back_to_register(request))}")

    messages.error(request, 'The payment wasn’t recorded. Please fix the highlighted fields.')
    return render(
        request,
        'main/staff/invoice_form.html',
        {
            'form': InvoiceForm(instance=invoice),
            'invoice': invoice,
            'payment_form': form,
            'payments': invoice.payments.select_related('recorded_by'),
            'back_url': _back_to_register(request),
        },
        status=400,
    )


@staff_required
@require_POST
def invoice_remove_payment(request, pk, payment_pk):
    """Undo a payment recorded by mistake; its amount comes off the received total."""
    payment = get_object_or_404(Payment, pk=payment_pk, invoice_id=pk)
    payment.remove()
    messages.success(request, f'Removed the ${payment.amount:,.2f} payment from {payment.date:%d %b %Y}.')
    return redirect(f"{reverse('staff_invoice_edit', args=[pk])}?next={quote_url(_back_to_register(request))}")


@staff_required
@require_POST
def invoice_inline_update(request, pk):
    """HTMX inline edit from the register table; returns the refreshed row."""
    invoice = get_object_or_404(Invoice, pk=pk)
    field = request.POST.get('field')
    value = request.POST.get('value', '')
    if field == 'client_email':
        return _update_client_email(request, invoice, value.strip())
    editable = {
        'amount_received',
        'invoice_amount',
        'receipt_no',
        'invoice_no',
        'qty',
        'notes',
        'payment_method',
        'job_details',
    }
    if field not in editable:
        return HttpResponse('Field is not editable.', status=400)

    try:
        if field in ('amount_received', 'invoice_amount'):
            setattr(invoice, field, value or 0)
        elif field == 'qty':
            setattr(invoice, field, int(value or 0))
        else:
            setattr(invoice, field, value)
        invoice.full_clean(exclude=['customer', 'quote'])
    except Exception:
        return HttpResponse('That value could not be saved.', status=400)

    invoice.save()
    return render(request, 'main/staff/_register_row.html', {'invoice': invoice})


def _update_client_email(request, invoice, email):
    """Set where reminders go for this client — on every unpaid row of theirs.

    Clients appear on many rows (one per job), so an address typed once is
    copied to their other entries that have none, rather than having to be
    typed into each.
    """
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    if email:
        try:
            validate_email(email)
        except ValidationError:
            return HttpResponse('That isn\u2019t a valid email address.', status=400)
    invoice.client_email = email.lower()
    invoice.save(update_fields=['client_email'])
    if email and invoice.client_name:
        Invoice.objects.filter(
            client_name__iexact=invoice.client_name, client_email=''
        ).update(client_email=email.lower())
    return render(request, 'main/staff/_register_row.html', {'invoice': invoice})


@staff_required
@require_POST
def invoice_send_reminder(request, pk):
    """Send one payment reminder now, from the register row."""
    from .emails import send_payment_reminder

    invoice = get_object_or_404(Invoice.objects.select_related('customer__user'), pk=pk)
    if invoice.balance <= 0 or invoice.payment_status in (Invoice.PAID, Invoice.TBC):
        messages.error(request, 'There is nothing outstanding on that entry.')
    elif not invoice.contact_email:
        messages.error(request, f'Add an email for {invoice.client} first.')
    else:
        try:
            send_payment_reminder(invoice)
        except Exception:
            messages.error(request, 'The reminder could not be sent. Check the email settings.')
        else:
            messages.success(
                request, f'Reminder for ${invoice.balance:,.2f} sent to {invoice.contact_email}.'
            )
    return redirect(_back_to_register(request))


@staff_required
@require_POST
def register_send_reminders(request):
    """Run the daily reminder pass now: every overdue client due a reminder."""
    from .tasks import send_payment_reminders_task

    result = send_payment_reminders_task()
    reminded, overdue = len(result['reminded']), len(result['overdue'])
    if reminded:
        messages.success(
            request,
            f'Sent {reminded} reminder{"s" if reminded != 1 else ""}. '
            'The office has been emailed the overdue summary.',
        )
    else:
        messages.info(
            request,
            f'No reminders were due — {overdue} overdue, but each was either reminded in the '
            'last week or has no email on file.' if overdue else 'Nothing is overdue.',
        )
    return redirect('staff_register')


#: Session key holding an uploaded CSV between the preview and the confirm step.
IMPORT_SESSION_KEY = 'register_import_csv'


@staff_required
def register_import(request):
    """Upload a CSV of the register, preview what will change, then confirm.

    The file is parsed twice: once to preview, and again on confirm, from the
    copy kept in the session, so nothing is written until staff have seen the
    preview and the result reflects the register as it is at that moment.
    """
    from . import register_import as importer

    if request.method == 'POST' and 'confirm' in request.POST:
        stored = request.session.get(IMPORT_SESSION_KEY)
        if not stored:
            messages.error(request, 'That import has expired — please upload the file again.')
            return redirect('staff_register_import')
        result = importer.parse(importer.read_csv(stored['data'].encode('utf-8')))
        counts = importer.apply(result)
        request.session.pop(IMPORT_SESSION_KEY, None)
        messages.success(
            request,
            f'Imported {stored["name"]}: {counts["created"]} new, {counts["updated"]} updated, '
            f'{counts["unchanged"]} already up to date.',
        )
        return redirect('staff_register')

    context = {'max_mb': importer.MAX_UPLOAD_BYTES // (1024 * 1024)}
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if not upload:
            context['error'] = 'Choose a CSV file to import.'
        elif not upload.name.lower().endswith('.csv'):
            context['error'] = (
                'That isn\u2019t a CSV file. In Excel use File \u2192 Save As \u2192 '
                'CSV UTF-8, then upload that.'
            )
        else:
            try:
                rows = importer.read_csv(upload.read())
                result = importer.parse(rows)
            except importer.RegisterImportError as exc:
                context['error'] = str(exc)
            else:
                # Stored as text: the session serialiser only takes JSON types.
                request.session[IMPORT_SESSION_KEY] = {
                    'name': upload.name,
                    'data': '\n'.join(_csv_line(row) for row in rows),
                }
                context.update({
                    'result': result,
                    'filename': upload.name,
                    'new_count': result.count('create'),
                    'updated_count': result.count('update'),
                    'unchanged_count': result.count('unchanged'),
                    'totals': {
                        'invoiced': sum((r.fields['invoice_amount'] for r in result.rows), 0),
                        'received': sum((r.fields['amount_received'] for r in result.rows), 0),
                        'balance': sum((r.balance for r in result.rows), 0),
                    },
                })
    return render(request, 'main/staff/register_import.html', context)


def _csv_line(row):
    buffer = io.StringIO()
    csv.writer(buffer).writerow(['' if cell is None else cell for cell in row])
    return buffer.getvalue().rstrip('\r\n')


@staff_required
def register_import_template(request):
    """A blank CSV with the register's columns, for preparing future imports."""
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="inkpro-register-template.csv"'
    response.write('\ufeff')  # BOM, so Excel opens it as UTF-8
    writer = csv.writer(response)
    writer.writerow([label for _, label in REGISTER_COLUMNS[:8]] + ['Payment Method', 'Email', 'Notes'])
    writer.writerow([
        timezone.localdate().strftime('%d-%b-%Y'), 'Example Client Ltd', 'Pull-up banner 850mm x 2m',
        1, 'INV-1001', '450.00', '', '0.00', 'Bank transfer', 'accounts@example.com', '',
    ])
    return response
