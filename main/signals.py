"""Staff alerts that must fire however a quote comes into being.

A quote can be created through the website's quote builder, in Django admin,
by a script or by a management command. Hanging the alert on the model rather
than on one view means staff hear about every new request, whichever way it
arrived.
"""

import threading
from contextlib import contextmanager

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Quote

#: Statuses that are not a request staff need to act on: a basket still being
#: filled in, or an abandoned one being tidied away.
NOT_A_REQUEST = {Quote.DRAFT, Quote.EXPIRED}

#: Statuses in which staff have a quote up for a manager's approval.
IN_REVIEW = {Quote.IN_REVIEW, Quote.REVISED}

_state = threading.local()


@contextmanager
def new_quote_alerts_suppressed():
    """For bulk jobs such as demo data, which would otherwise email per quote."""
    previous = getattr(_state, 'suppressed', False)
    _state.suppressed = True
    try:
        yield
    finally:
        _state.suppressed = previous


@contextmanager
def new_request_alert_suppressed():
    """For quotes staff write themselves: they are not a request from outside,
    so only the approval alert should fire, not the new-request one."""
    previous = getattr(_state, 'skip_new_request', False)
    _state.skip_new_request = True
    try:
        yield
    finally:
        _state.skip_new_request = previous


@receiver(post_save, sender=Quote)
def quote_alerts(sender, instance, created, raw=False, **kwargs):
    previous = instance._saved_status
    instance._saved_status = instance.status

    if raw or getattr(_state, 'suppressed', False):
        return
    from_outside = not getattr(_state, 'skip_new_request', False)
    alert_managers_to_review(instance, previous, from_outside)
    if from_outside:
        alert_staff_to_new_quote(instance, created, previous)


def alert_managers_to_review(instance, previous, from_outside=True):
    """A quote now needs a manager to approve it.

    Fires when a customer submits (or resubmits) a request, and once per trip
    into review, whether a staff member wrote the quote, changed a customer's
    request or reopened a sent one; edits made while it sits in review do not
    fire again. A quote staff are writing passes through SUBMITTED on its way
    into review, so only the second step counts for it.
    """
    submitted = instance.status == Quote.SUBMITTED and previous != Quote.SUBMITTED and from_outside
    into_review = instance.status in IN_REVIEW and previous not in IN_REVIEW
    if not (submitted or into_review):
        return

    from .tasks import notify_managers_approval_request_task, run_task

    pk = instance.pk
    transaction.on_commit(lambda: run_task(notify_managers_approval_request_task, pk))


def alert_staff_to_new_quote(instance, created, previous):
    if instance.status in NOT_A_REQUEST:
        return
    # Brand new and already a request (admin, scripts), or a draft that has
    # just been submitted (the quote builder). Anything else has alerted before.
    if not (created or previous in (None, Quote.DRAFT)):
        return

    from .tasks import notify_staff_new_quote_task, run_task

    pk = instance.pk
    # After commit: in admin the line items are saved after the quote itself,
    # in the same transaction, and the alert should show them and the total.
    transaction.on_commit(lambda: run_task(notify_staff_new_quote_task, pk))
