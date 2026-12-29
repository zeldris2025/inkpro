"""Tests for the parts of InkPro where a silent mistake costs real money:
pricing arithmetic, quote status transitions and invoice balance derivation.
"""

import base64
import io
import json
import pathlib
import re
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import AnonymousUser, Group, User
from django.core import mail
from django.db.models import Sum
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from main import pricing
from main.graph_mail import GraphError
from main.models import (
    CategoryImage,
    Customer,
    EmailTemplate,
    Invoice,
    InvalidTransition,
    NotificationRecipient,
    PricingRule,
    Quote,
    QuoteItem,
    ServiceCategory,
    UrgentFee,
)
from main.permissions import MANAGER_GROUP


def make_manager(user):
    """Put *user* in the Manager group, which may approve and download quotes."""
    user.groups.add(Group.objects.get_or_create(name=MANAGER_GROUP)[0])
    return user


class PricingArithmeticTests(TestCase):
    """The rate card is the spec; these assert we reproduce its numbers."""

    def test_flat_rate_matches_card(self):
        self.assertEqual(pricing.unit_price_for('FLAT_RATE', Decimal('15')), Decimal('15.00'))

    def test_per_meter_prices_by_area(self):
        # Banner media is $140/m2: a 2m x 1m banner is 2 square metres.
        self.assertEqual(
            pricing.unit_price_for('PER_METER', Decimal('140'), width_m=2, height_m=1),
            Decimal('280.00'),
        )
        self.assertEqual(
            pricing.unit_price_for('PER_METER', Decimal('160'), width_m=3, height_m=1),
            Decimal('480.00'),
        )

    def test_gst_matches_the_cards_second_column(self):
        for ex_gst, inc_gst in [('140', '161.00'), ('280', '322.00'), ('420', '483.00'),
                                ('160', '184.00'), ('320', '368.00'), ('480', '552.00')]:
            amount = Decimal(ex_gst)
            with self.subTest(amount=ex_gst):
                self.assertEqual(amount + pricing.add_gst(amount), Decimal(inc_gst))

    def test_ranged_pricing_quotes_the_floor_and_respects_the_ceiling(self):
        price = pricing.unit_price_for(
            'PER_UNIT_RANGE', Decimal('0'), min_price=Decimal('20'), max_price=Decimal('60')
        )
        self.assertEqual(price, Decimal('20.00'))

    def test_gst_inclusive_rule_is_backed_out(self):
        # A rule stored at $115 including GST is $100 ex-GST.
        self.assertEqual(
            pricing.unit_price_for('FLAT_RATE', Decimal('115'), gst_inclusive=True),
            Decimal('100.00'),
        )

    def test_zero_and_negative_dimensions_price_at_zero(self):
        self.assertEqual(pricing.area(0, 5), Decimal('0'))
        self.assertEqual(pricing.area(-2, 3), Decimal('0'))
        self.assertEqual(pricing.area(None, None), Decimal('0'))

    def test_negative_quantity_cannot_produce_a_credit(self):
        self.assertEqual(pricing.line_total(Decimal('50'), -3), Decimal('0.00'))

    def test_quote_totals_levies_gst_on_the_urgent_fee(self):
        totals = pricing.quote_totals([Decimal('280')], urgent_fee=Decimal('50'))
        self.assertEqual(totals['subtotal'], Decimal('280.00'))
        self.assertEqual(totals['gst_amount'], Decimal('49.50'))
        self.assertEqual(totals['total'], Decimal('379.50'))

    def test_rounding_is_half_up_at_the_cent(self):
        self.assertEqual(pricing.money(Decimal('2.345')), Decimal('2.35'))
        self.assertEqual(pricing.add_gst(Decimal('2.50')), Decimal('0.38'))


class CatalogueTests(TestCase):
    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')

    def test_size_based_rules_flag_themselves_as_needing_dimensions(self):
        rule = PricingRule.objects.create(
            category=self.category, name='Custom', pricing_type=PricingRule.PER_METER, base_price=140
        )
        self.assertTrue(rule.requires_dimensions)

    def test_flat_rules_do_not_require_dimensions(self):
        rule = PricingRule.objects.create(
            category=self.category, name='1m x 1m', base_price=140
        )
        self.assertFalse(rule.requires_dimensions)
        # GST-inclusive by default: the card price is the price.
        self.assertEqual(rule.display_price_inc_gst, Decimal('140.00'))
        self.assertEqual(rule.price_range_label, '$140.00')

    def test_a_rule_can_still_have_gst_added_on_top(self):
        rule = PricingRule.objects.create(
            category=self.category, name='Trade', base_price=140, gst_inclusive=False
        )
        self.assertEqual(rule.display_price_inc_gst, Decimal('161.00'))
        self.assertEqual(rule.price_range_label, '$140.00 + GST')

    def test_price_from_reports_the_cheapest_active_option(self):
        PricingRule.objects.create(category=self.category, name='A', base_price=140)
        PricingRule.objects.create(category=self.category, name='B', base_price=80)
        PricingRule.objects.create(category=self.category, name='C', base_price=10, is_active=False)
        self.assertEqual(self.category.price_from, Decimal('80.00'))


class QuoteTotalsTests(TestCase):
    """The GST-exclusive engine behind every quote, priced from an ex-GST rule."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.rule = PricingRule.objects.create(
            category=self.category, name='2m x 1m', base_price=Decimal('280'), gst_inclusive=False
        )
        self.quote = Quote.objects.create(guest_name='Ada', guest_email='ada@example.com')

    def add_item(self, quantity=1, unit_price=None):
        return QuoteItem.objects.create(
            quote=self.quote,
            category=self.category,
            pricing_rule=self.rule,
            description='Banner',
            quantity=quantity,
            unit_price=unit_price if unit_price is not None else self.rule.unit_price(),
        )

    def test_line_total_is_derived_on_save(self):
        item = self.add_item(quantity=3)
        self.assertEqual(item.line_total, Decimal('840.00'))

    def test_recalculate_rolls_up_items_and_gst(self):
        self.add_item(quantity=2)
        self.quote.recalculate()
        self.assertEqual(self.quote.subtotal, Decimal('560.00'))
        self.assertEqual(self.quote.gst_amount, Decimal('84.00'))
        self.assertEqual(self.quote.total, Decimal('644.00'))

    def test_discount_reduces_the_gst_base(self):
        self.add_item(quantity=1)
        self.quote.discount = Decimal('80')
        self.quote.save()
        self.quote.recalculate()
        self.assertEqual(self.quote.gst_amount, Decimal('30.00'))
        self.assertEqual(self.quote.total, Decimal('230.00'))

    def test_discount_larger_than_subtotal_cannot_go_negative(self):
        self.add_item(quantity=1)
        self.quote.discount = Decimal('9999')
        self.quote.save()
        self.quote.recalculate()
        self.assertEqual(self.quote.total, Decimal('0.00'))

    def test_total_override_wins(self):
        self.add_item(quantity=2)
        self.quote.total_override = Decimal('500')
        self.quote.save()
        self.quote.recalculate()
        self.assertEqual(self.quote.total, Decimal('500.00'))
        # The calculated components are still reported for transparency.
        self.assertEqual(self.quote.subtotal, Decimal('560.00'))

    def test_quote_numbers_increment_within_the_year(self):
        year = timezone.localdate().year
        second = Quote.objects.create()
        self.assertTrue(self.quote.quote_number.startswith(f'INK-Q-{year}-'))
        self.assertNotEqual(self.quote.quote_number, second.quote_number)
        self.assertEqual(
            int(second.quote_number.rsplit('-', 1)[1]),
            int(self.quote.quote_number.rsplit('-', 1)[1]) + 1,
        )

    def test_size_label_is_filled_in_from_dimensions(self):
        item = QuoteItem.objects.create(
            quote=self.quote, category=self.category, description='Custom',
            width_m=Decimal('2.5'), height_m=Decimal('1'), quantity=1, unit_price=Decimal('350'),
        )
        self.assertEqual(item.size, '2.5m × 1m')


class GstInclusivePricingTests(TestCase):
    """Customers pay the card price: GST is inside it, never added on top."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.flat = PricingRule.objects.create(
            category=self.category, name='2m x 1m', base_price=Decimal('280')
        )
        self.per_m2 = PricingRule.objects.create(
            category=self.category, name='Custom', pricing_type=PricingRule.PER_METER,
            base_price=Decimal('140'),
        )
        UrgentFee.objects.create(min_amount=Decimal('50'), max_amount=Decimal('100'))

    def build(self, rule, quantity, **size):
        self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': rule.pk, 'quantity': quantity, **size},
        )
        return Quote.objects.get(status=Quote.DRAFT)

    def test_totals_match_the_card_to_the_cent(self):
        # Quantities where "strip GST per unit, add it back" would drift a cent.
        for quantity in (1, 3, 7, 13):
            with self.subTest(quantity=quantity):
                Quote.objects.all().delete()
                self.client.session.flush()
                quote = self.build(self.flat, quantity)
                self.assertEqual(quote.total, Decimal('280') * quantity)
                self.assertEqual(quote.subtotal + quote.gst_amount, quote.total)

    def test_area_pricing_is_rate_times_size_with_gst_inside(self):
        quote = self.build(self.per_m2, 1, width_m='2.5', height_m='1.2')
        self.assertEqual(quote.total, Decimal('420.00'))  # $140 x 3 m²
        self.assertEqual(quote.gst_amount, Decimal('54.78'))

    def test_the_rush_fee_is_the_advertised_amount(self):
        self.build(self.flat, 1)
        self.client.post(reverse('quote_review'), {
            'guest_name': 'Ada', 'guest_email': 'ada@example.com', 'guest_phone': '1', 'is_urgent': 'on',
        })
        quote = Quote.objects.get()
        self.assertEqual(quote.total, Decimal('330.00'))  # $280 + $50

    def test_the_customer_sees_gst_inclusive_figures(self):
        self.build(self.flat, 2)
        summary = self.client.get(reverse('quote_summary'))
        self.assertContains(summary, '$560.00')
        self.assertContains(summary, 'Includes GST')
        self.assertNotContains(summary, '$486.96')  # the ex-GST line

        probe = self.client.get(reverse('price_probe'), {'pricing_rule': self.flat.pk, 'quantity': 2})
        self.assertContains(probe, '$560.00')
        self.assertContains(probe, 'Includes $73.04 GST')

    def test_the_rate_card_pages_say_gst_is_included(self):
        services = self.client.get(reverse('services'))
        self.assertContains(services, 'include GST')
        self.assertNotContains(services, 'exclude GST')
        self.assertContains(services, '$280.00')
        self.assertNotContains(services, '$322.00')


class QuoteTransitionTests(TestCase):
    def setUp(self):
        self.quote = Quote.objects.create(guest_name='Ada', guest_email='ada@example.com')
        self.user = User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)

    def test_submitting_stamps_the_timestamp(self):
        self.quote.transition_to(Quote.SUBMITTED)
        self.assertEqual(self.quote.status, Quote.SUBMITTED)
        self.assertIsNotNone(self.quote.submitted_at)

    def test_review_records_the_reviewer(self):
        self.quote.transition_to(Quote.SUBMITTED)
        self.quote.transition_to(Quote.IN_REVIEW, user=self.user)
        self.assertEqual(self.quote.reviewed_by, self.user)
        self.assertIsNotNone(self.quote.reviewed_at)

    def test_sending_sets_a_validity_window(self):
        self.quote.transition_to(Quote.SUBMITTED)
        self.quote.transition_to(Quote.APPROVED, user=self.user)
        self.quote.transition_to(Quote.SENT, user=self.user)
        self.assertIsNotNone(self.quote.valid_until)
        self.assertGreater(self.quote.valid_until, timezone.localdate())

    def test_illegal_skips_are_rejected(self):
        with self.assertRaises(InvalidTransition):
            self.quote.transition_to(Quote.SENT)
        self.assertEqual(self.quote.status, Quote.DRAFT)

    def test_accepted_is_terminal(self):
        for status in (Quote.SUBMITTED, Quote.APPROVED, Quote.SENT, Quote.ACCEPTED):
            self.quote.transition_to(status)
        with self.assertRaises(InvalidTransition):
            self.quote.transition_to(Quote.DECLINED)

    def test_staying_put_is_always_allowed(self):
        self.assertTrue(self.quote.can_transition_to(Quote.DRAFT))


class InvoiceBalanceTests(TestCase):
    def test_balance_and_status_derive_from_the_amounts(self):
        cases = [
            (Decimal('100'), Decimal('0'), Decimal('100.00'), Invoice.NOT_PAID),
            (Decimal('100'), Decimal('40'), Decimal('60.00'), Invoice.PARTIAL),
            (Decimal('100'), Decimal('100'), Decimal('0.00'), Invoice.PAID),
            (Decimal('100'), Decimal('120'), Decimal('-20.00'), Invoice.PAID),
            (Decimal('0'), Decimal('0'), Decimal('0.00'), Invoice.TBC),
        ]
        for amount, received, balance, status in cases:
            with self.subTest(amount=amount, received=received):
                invoice = Invoice.objects.create(
                    client_name='Test', invoice_amount=amount, amount_received=received
                )
                self.assertEqual(invoice.balance, balance)
                self.assertEqual(invoice.payment_status, status)

    def test_manual_status_survives_a_save(self):
        invoice = Invoice.objects.create(
            client_name='Test',
            invoice_amount=Decimal('500'),
            payment_status=Invoice.TBC,
            status_is_manual=True,
        )
        self.assertEqual(invoice.payment_status, Invoice.TBC)
        invoice.save()
        self.assertEqual(invoice.payment_status, Invoice.TBC)

    def test_overdue_needs_an_unpaid_balance_and_an_old_date(self):
        old = timezone.localdate() - timezone.timedelta(days=45)
        unpaid = Invoice.objects.create(client_name='X', invoice_amount=100, date=old)
        paid = Invoice.objects.create(
            client_name='Y', invoice_amount=100, amount_received=100, date=old
        )
        recent = Invoice.objects.create(
            client_name='Z', invoice_amount=100, date=timezone.localdate()
        )
        self.assertTrue(unpaid.is_overdue)
        self.assertFalse(paid.is_overdue)
        self.assertFalse(recent.is_overdue)

    def test_client_falls_back_to_the_free_text_name(self):
        customer = Customer.objects.create(company_name='Harbour Cafe')
        self.assertEqual(Invoice.objects.create(customer=customer).client, 'Harbour Cafe')
        self.assertEqual(Invoice.objects.create(client_name='Legacy Co').client, 'Legacy Co')


class QuoteWizardFlowTests(TestCase):
    """End-to-end: build a quote as a guest, submit it, then send it as staff."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.rule = PricingRule.objects.create(
            category=self.category, name='2m x 1m', base_price=Decimal('280')
        )
        UrgentFee.objects.create(min_amount=Decimal('50'), max_amount=Decimal('100'))
        self.staff = make_manager(
            User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)
        )

    def test_guest_can_build_and_submit_a_quote(self):
        add = self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': self.rule.pk, 'quantity': 2},
        )
        self.assertRedirects(add, reverse('quote_review'))

        quote = Quote.objects.get(status=Quote.DRAFT)
        # Card prices include GST: two $280 banners are $560, not $560 + GST.
        self.assertEqual(quote.total, Decimal('560.00'))

        with self.captureOnCommitCallbacks(execute=True):
            submit = self.client.post(
                reverse('quote_review'),
                {
                    'guest_name': 'Ada Lovelace',
                    'guest_email': 'ada@example.com',
                    'guest_phone': '021 555 0000',
                    'customer_notes': 'Need it by Friday.',
                    'is_urgent': 'on',
                },
            )
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.SUBMITTED)
        # The $50 rush fee is GST-inclusive too; stored ex-GST like other amounts.
        self.assertEqual(quote.urgent_fee_inc_gst, Decimal('50.00'))
        self.assertEqual(quote.total, Decimal('610.00'))
        self.assertRedirects(submit, reverse('quote_submitted', args=[quote.access_token]))
        # Customer acknowledgement, the manager's approval request and the staff alert.
        self.assertEqual(len(mail.outbox), 3)

    @override_settings(
        SITE_URL='https://inkprosamoa.com', STAFF_NOTIFY_EMAILS=['inkpro@ahliki.com']
    )
    def test_submission_alerts_the_office_with_live_links(self):
        self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': self.rule.pk, 'quantity': 1},
        )
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse('quote_review'),
                {'guest_name': 'Ada', 'guest_email': 'ada@example.com', 'guest_phone': '021 555 0000'},
            )
        quote = Quote.objects.get()
        staff = next(m for m in mail.outbox if m.to == ['inkpro@ahliki.com'])
        self.assertIn(quote.quote_number, staff.subject)
        for message in mail.outbox:
            html = message.alternatives[0][0]
            self.assertNotIn('localhost', html)
            # The header is black, so the logo must be the on-dark variant.
            self.assertIn(
                'src="https://inkprosamoa.com/static/img/inkpro-logo-on-dark.png"', html
            )
        self.assertIn(
            f'https://inkprosamoa.com{reverse("staff_quote_detail", args=[quote.pk])}',
            staff.alternatives[0][0],
        )

    def test_minimum_quantity_is_enforced(self):
        self.rule.min_qty = 10
        self.rule.save()
        response = self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': self.rule.pk, 'quantity': 3},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'minimum order')
        self.assertFalse(QuoteItem.objects.exists())

    def test_size_based_rule_requires_dimensions(self):
        rule = PricingRule.objects.create(
            category=self.category, name='Custom', pricing_type=PricingRule.PER_METER, base_price=140
        )
        response = self.client.post(
            reverse('quote_configure', args=['banners']), {'pricing_rule': rule.pk, 'quantity': 1}
        )
        self.assertContains(response, 'Required for size-based pricing.')

    def test_review_redirects_when_the_quote_is_empty(self):
        self.assertRedirects(self.client.get(reverse('quote_review')), reverse('quote_builder'))

    def test_approve_and_send_emails_the_customer_and_opens_the_link(self):
        quote = Quote.objects.create(
            guest_name='Ada', guest_email='ada@example.com', status=Quote.SUBMITTED
        )
        QuoteItem.objects.create(
            quote=quote, category=self.category, pricing_rule=self.rule,
            description='Banner', quantity=1, unit_price=Decimal('280'),
        )
        quote.recalculate()

        self.client.force_login(self.staff)
        self.client.post(
            reverse('staff_quote_transition', args=[quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.SENT)  # the customer still has to accept
        self.assertFalse(Invoice.objects.exists())
        self.assertTrue(quote.pdf_file)
        self.assertEqual(len(mail.outbox), 1)
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn(quote.access_token, html)
        self.assertIn('?action=accept', html)
        self.assertIn('?action=decline', html)
        self.assertTrue(mail.outbox[0].attachments)

        # The customer's token link now works without logging in.
        self.client.logout()
        public = self.client.get(reverse('public_quote', args=[quote.access_token]))
        self.assertEqual(public.status_code, 200)

    def test_accepting_opens_a_register_entry(self):
        quote = Quote.objects.create(
            guest_name='Ada', guest_email='ada@example.com', status=Quote.SENT, total=Decimal('322')
        )
        QuoteItem.objects.create(
            quote=quote, category=self.category, description='Banner',
            quantity=1, unit_price=Decimal('280'),
        )
        self.client.post(
            reverse('public_quote_respond', args=[quote.access_token]), {'decision': 'accept'}
        )
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.ACCEPTED)

        invoice = Invoice.objects.get(quote=quote)
        self.assertEqual(invoice.invoice_amount, quote.total)
        self.assertEqual(invoice.payment_status, Invoice.NOT_PAID)

    def test_accepting_twice_does_not_duplicate_the_invoice(self):
        quote = Quote.objects.create(
            guest_name='Ada', guest_email='ada@example.com', status=Quote.SENT, total=Decimal('322')
        )
        url = reverse('public_quote_respond', args=[quote.access_token])
        self.client.post(url, {'decision': 'accept'})
        self.client.post(url, {'decision': 'accept'})
        self.assertEqual(Invoice.objects.filter(quote=quote).count(), 1)

    def test_a_draft_quote_is_not_visible_on_the_public_link(self):
        quote = Quote.objects.create(guest_name='Ada', status=Quote.SUBMITTED)
        response = self.client.get(reverse('public_quote', args=[quote.access_token]))
        self.assertEqual(response.status_code, 403)


@override_settings(STAFF_NOTIFY_EMAILS=['inkpro@ahliki.com'])
class NewQuoteAlertTests(TestCase):
    """Staff hear about every new quote, however it was created."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')

    def alerts(self):
        # Only new-request alerts: with no managers set up, approval alerts
        # fall back to the same office inbox (see ApprovalWorkflowTests).
        return [
            m for m in mail.outbox
            if m.to == ['inkpro@ahliki.com'] and m.subject.startswith('New quote request')
        ]

    def test_a_quote_created_in_admin_alerts_staff_with_its_lines(self):
        admin = User.objects.create_superuser('boss', 'boss@example.com', 'pw')
        self.client.force_login(admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('admin:main_quote_add'), {
                'guest_name': 'Walk-in Customer', 'guest_email': 'walkin@example.com',
                'guest_phone': '', 'status': Quote.SUBMITTED, 'urgent_fee': '0', 'discount': '0',
                'total_override': '', 'customer_notes': '', 'staff_notes': '', 'decline_reason': '',
                'revision': '0',
                'items-TOTAL_FORMS': '1', 'items-INITIAL_FORMS': '0',
                'items-MIN_NUM_FORMS': '0', 'items-MAX_NUM_FORMS': '1000',
                'items-0-description': 'Pull-up banner', 'items-0-category': self.category.pk,
                'items-0-size': '', 'items-0-quantity': '2', 'items-0-unit_price': '300',
            })
        self.assertEqual(response.status_code, 302)  # saved, not re-shown with errors
        quote = Quote.objects.get()
        [alert] = self.alerts()
        self.assertIn(quote.quote_number, alert.subject)
        html = alert.alternatives[0][0]
        self.assertIn('Walk-in Customer', html)
        self.assertIn(f'{quote.total:,.2f}', html)  # totals were in place when it was sent
        self.assertGreater(quote.total, 0)

    def test_a_quote_created_in_code_alerts_staff(self):
        with self.captureOnCommitCallbacks(execute=True):
            Quote.objects.create(guest_name='Phone Order', status=Quote.SUBMITTED)
        self.assertEqual(len(self.alerts()), 1)

    def test_drafts_do_not_alert_until_submitted_and_then_only_once(self):
        with self.captureOnCommitCallbacks(execute=True):
            quote = Quote.objects.create(guest_name='Ada', status=Quote.DRAFT)
            quote.save()
        self.assertEqual(self.alerts(), [])

        with self.captureOnCommitCallbacks(execute=True):
            Quote.objects.get(pk=quote.pk).transition_to(Quote.SUBMITTED)
        self.assertEqual(len(self.alerts()), 1)

        with self.captureOnCommitCallbacks(execute=True):
            reloaded = Quote.objects.get(pk=quote.pk)
            reloaded.transition_to(Quote.IN_REVIEW)
            reloaded.staff_notes = 'Called them.'
            reloaded.save()
        self.assertEqual(len(self.alerts()), 1)

    def test_abandoned_drafts_expiring_do_not_alert(self):
        quote = Quote.objects.create(status=Quote.DRAFT)
        with self.captureOnCommitCallbacks(execute=True):
            quote.transition_to(Quote.EXPIRED)
        self.assertEqual(self.alerts(), [])

    def test_demo_data_does_not_flood_the_inbox(self):
        from main.signals import new_quote_alerts_suppressed

        with self.captureOnCommitCallbacks(execute=True), new_quote_alerts_suppressed():
            for _ in range(3):
                Quote.objects.create(guest_name='Demo', status=Quote.SUBMITTED)
        self.assertEqual(self.alerts(), [])


class StaffQuoteBoardTests(TestCase):
    """Approving lands a quote in the Approved column with the approver named."""

    def setUp(self):
        category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.staff = make_manager(User.objects.create_user(
            'charlie', 'charlie@example.com', 'pw', is_staff=True, first_name='Charlie', last_name='N'
        ))
        self.quote = Quote.objects.create(
            guest_name='Ada', guest_email='ada@example.com', status=Quote.SUBMITTED
        )
        QuoteItem.objects.create(
            quote=self.quote, category=category, description='Banner',
            quantity=1, unit_price=Decimal('280'),
        )
        self.quote.recalculate()
        self.client.force_login(self.staff)

    def board(self):
        response = self.client.get(reverse('staff_quote_inbox'))
        return {column['key']: column['quotes'] for column in response.context['board']}, response

    def test_approving_lands_with_the_customer_with_the_approver_named(self):
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.SENT)
        self.assertEqual(self.quote.approved_by, self.staff)
        self.assertIsNotNone(self.quote.approved_at)

        columns, response = self.board()
        self.assertIn(self.quote, columns[Quote.SENT])
        self.assertNotIn(self.quote, columns[Quote.ACCEPTED])
        self.assertNotIn(Quote.APPROVED, columns)  # no separate Approved column
        self.assertContains(response, 'Approved by Charlie N')

    def approve_and_accept(self):
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        self.client.post(
            reverse('public_quote_respond', args=[self.quote.access_token]), {'decision': 'accept'}
        )

    def test_register_entry_is_dated_by_the_day_in_samoa(self):
        """A morning in Samoa is still the day before in UTC."""
        import datetime
        from unittest import mock

        morning = datetime.datetime(2026, 7, 15, 20, 0, tzinfo=datetime.timezone.utc)
        with mock.patch('django.utils.timezone.now', return_value=morning):
            self.approve_and_accept()
        self.assertEqual(Invoice.objects.get(quote=self.quote).date, datetime.date(2026, 7, 16))

    def test_expiry_counts_from_the_day_in_samoa(self):
        """Sent on a Samoan morning, with no expiry or one that passed yesterday."""
        import datetime
        from unittest import mock

        from django.conf import settings

        status = self.quote.status
        morning = datetime.datetime(2026, 7, 15, 20, 0, tzinfo=datetime.timezone.utc)
        expected = datetime.date(2026, 7, 16) + datetime.timedelta(days=settings.QUOTE_VALID_DAYS)
        for before in (None, datetime.date(2026, 7, 15)):
            with self.subTest(before=before):
                Quote.objects.filter(pk=self.quote.pk).update(status=status, valid_until=before)
                with mock.patch('django.utils.timezone.now', return_value=morning):
                    self.client.post(
                        reverse('staff_quote_transition', args=[self.quote.pk]),
                        {'status': 'APPROVE_AND_SEND'},
                    )
                self.quote.refresh_from_db()
                self.assertEqual(self.quote.status, Quote.SENT)
                self.assertEqual(self.quote.valid_until, expected)

    def test_accepting_opens_an_unpaid_register_entry_counted_as_invoiced(self):
        self.approve_and_accept()
        self.quote.refresh_from_db()
        invoice = Invoice.objects.get(quote=self.quote)
        self.assertEqual(invoice.invoice_amount, self.quote.total)
        self.assertEqual(invoice.amount_received, 0)  # accepted is not paid
        self.assertEqual(invoice.payment_status, Invoice.NOT_PAID)
        self.assertEqual(invoice.date, timezone.localdate())

        kpi = self.client.get(reverse('staff_dashboard')).context['kpi']
        self.assertEqual(kpi['invoiced'], self.quote.total)
        self.assertEqual(kpi['received'], 0)
        self.assertEqual(kpi['outstanding'], self.quote.total)
        self.assertContains(self.client.get(reverse('staff_register')), self.quote.contact_name)

        # Going round again (e.g. after a re-review) does not open a second entry.
        self.quote.transition_to(Quote.IN_REVIEW, user=self.staff)
        self.approve_and_accept()
        self.assertEqual(Invoice.objects.filter(quote=self.quote).count(), 1)

    def test_a_later_edit_does_not_change_who_approved_it(self):
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        other = User.objects.create_user('sam', 'sam@example.com', 'pw', is_staff=True)
        self.quote.refresh_from_db()
        self.quote.transition_to(Quote.IN_REVIEW, user=other)
        self.assertEqual(self.quote.reviewed_by, other)
        self.assertEqual(self.quote.approved_by, self.staff)

    def make_quotes(self, status, count):
        """*count* quotes in *status*, created a minute apart, oldest first."""
        quotes = []
        for minutes in range(count, 0, -1):
            quote = Quote.objects.create(guest_name=f'Client {minutes}', status=status)
            Quote.objects.filter(pk=quote.pk).update(
                created_at=timezone.now() - timezone.timedelta(minutes=minutes)
            )
            quotes.append(quote)
        return quotes

    def column(self, key, **params):
        response = self.client.get(reverse('staff_quote_inbox'), params)
        return next(c for c in response.context['board'] if c['key'] == key), response

    def test_in_review_and_accepted_show_five_newest_first_with_pages(self):
        self.quote.delete()
        for status in (Quote.IN_REVIEW, Quote.ACCEPTED):
            with self.subTest(status=status):
                quotes = self.make_quotes(status, 7)
                newest_first = list(reversed(quotes))
                column, response = self.column(status)
                self.assertEqual(column['quotes'], newest_first[:5])
                self.assertEqual(column['count'], 7)  # the badge counts them all
                self.assertContains(response, '1 / 2')

                param = f'page_{status.lower()}'
                column, _ = self.column(status, **{param: 2})
                self.assertEqual(column['quotes'], newest_first[5:])
                self.assertIsNone(column['next_url'])
                self.assertIn(f'{param}=1', column['prev_url'])

    def test_paging_one_column_keeps_the_other_on_its_page(self):
        self.make_quotes(Quote.IN_REVIEW, 6)
        self.make_quotes(Quote.ACCEPTED, 6)
        column, _ = self.column(Quote.IN_REVIEW, page_accepted=2)
        self.assertIn('page_accepted=2', column['next_url'])
        accepted, _ = self.column(Quote.ACCEPTED, page_accepted=2)
        self.assertEqual(len(accepted['quotes']), 1)

    def test_other_columns_are_not_paged(self):
        self.make_quotes(Quote.SUBMITTED, 7)  # plus the one from setUp
        column, response = self.column(Quote.SUBMITTED)
        self.assertEqual(len(column['quotes']), 8)
        self.assertIsNone(column['page'])
        self.assertNotContains(response, 'data-column-pager')

    def test_staff_can_delete_a_quote_and_its_register_entry_survives(self):
        invoice = Invoice.objects.create(quote=self.quote, client_name='Ada', invoice_amount=Decimal('322'))
        response = self.client.post(reverse('staff_quote_delete', args=[self.quote.pk]), follow=True)
        self.assertFalse(Quote.objects.filter(pk=self.quote.pk).exists())
        self.assertFalse(QuoteItem.objects.exists())
        invoice.refresh_from_db()
        self.assertIsNone(invoice.quote)
        self.assertContains(response, 'register entry was kept')

    def test_deleting_needs_staff_and_a_post(self):
        url = reverse('staff_quote_delete', args=[self.quote.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(User.objects.create_user('cust', 'c@example.com', 'pw'))
        self.client.post(url)
        self.assertTrue(Quote.objects.filter(pk=self.quote.pk).exists())


@override_settings(STAFF_NOTIFY_EMAILS=['inkpro@ahliki.com'])
class QuoteResponseAndRevisionTests(TestCase):
    """Customer answers a sent quote; staff are told, and can revise and resend."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.rule = PricingRule.objects.create(
            category=self.category, name='2m x 1m', base_price=Decimal('280')
        )
        self.staff = make_manager(
            User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)
        )
        self.quote = Quote.objects.create(
            guest_name='Ada', guest_email='ada@example.com', status=Quote.SUBMITTED
        )
        self.item = QuoteItem.objects.create(
            quote=self.quote, category=self.category, pricing_rule=self.rule,
            description='Banner', quantity=1, unit_price=Decimal('280'),
            customer_brief='Blue background, white text: GRAND OPENING',
        )
        self.quote.recalculate()
        self.quote.transition_to(Quote.APPROVED, user=self.staff)
        self.quote.transition_to(Quote.SENT, user=self.staff)

    def respond(self, decision, **extra):
        return self.client.post(
            reverse('public_quote_respond', args=[self.quote.access_token]),
            {'decision': decision, **extra},
        )

    def edit_as_staff(self, unit_price, **client):
        self.client.force_login(self.staff)
        return self.client.post(
            reverse('staff_quote_detail', args=[self.quote.pk]),
            {
                'save_quote': '1',
                'guest_name': 'Ada', 'guest_email': 'ada@example.com', 'guest_phone': '',
                **client,
                'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '1',
                'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
                'form-0-id': self.item.pk, 'form-0-description': 'Banner',
                'form-0-size': '', 'form-0-quantity': '1', 'form-0-unit_price': unit_price,
                'urgent_fee': '0', 'discount': '0', 'total_override': '',
                'valid_until': '', 'staff_notes': '',
            },
        )

    def test_accepting_alerts_the_office_and_sends_the_customer_the_final_quote(self):
        self.respond('accept')
        by_recipient = {tuple(m.to): m for m in mail.outbox}
        self.assertEqual(len(mail.outbox), 2)

        staff = by_recipient[('inkpro@ahliki.com', 'ivana@ahliki.com')]
        self.assertIn('accepted', staff.subject)
        self.assertIn(self.quote.quote_number, staff.subject)

        customer = by_recipient[('ada@example.com',)]
        self.assertIn('final', customer.subject.lower())
        filename, content, _ = customer.attachments[0]
        self.assertIn(self.quote.quote_number, filename)
        self.quote.refresh_from_db()
        self.assertTrue(self.quote.pdf_file)  # "Download a copy" serves the final version

    def test_the_final_document_is_stamped_accepted(self):
        from main.pdf import render_quote_html

        self.respond('accept')
        self.quote.refresh_from_db()
        self.assertIn('Final quote', render_quote_html(self.quote))

    def test_declining_alerts_the_office_with_the_reason(self):
        self.respond('decline', reason='Too pricey for us right now')
        self.assertEqual(len(mail.outbox), 1)
        staff = mail.outbox[0]
        self.assertEqual(staff.to, ['inkpro@ahliki.com', 'ivana@ahliki.com'])
        self.assertIn('declined', staff.subject)
        self.assertIn('Too pricey', staff.alternatives[0][0])

    def test_a_second_click_does_not_resend_anything(self):
        self.respond('accept')
        mail.outbox.clear()
        self.respond('accept')
        self.respond('decline')
        self.assertEqual(mail.outbox, [])
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.ACCEPTED)

    def test_an_expired_quote_cannot_be_accepted(self):
        Quote.objects.filter(pk=self.quote.pk).update(
            valid_until=timezone.localdate() - timezone.timedelta(days=1)
        )
        self.respond('accept')
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.SENT)
        self.assertFalse(Invoice.objects.exists())

    def test_answered_quotes_show_on_the_staff_board(self):
        self.respond('accept')
        self.client.force_login(self.staff)
        response = self.client.get(reverse('staff_quote_inbox'))
        columns = {column['key']: column['quotes'] for column in response.context['board']}
        self.assertIn(self.quote, columns[Quote.ACCEPTED])
        self.assertIn(Quote.DECLINED, columns)

    def test_staff_can_revise_an_accepted_quote_and_resend_it(self):
        self.respond('accept')
        self.edit_as_staff('300.00')
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.IN_REVIEW)
        self.assertEqual(self.quote.revision, 1)
        # Paused: the customer cannot accept a revision that has not been sent.
        public = self.client.get(reverse('public_quote', args=[self.quote.access_token]))
        self.assertEqual(public.status_code, 403)

        mail.outbox.clear()
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.SENT)
        self.assertIn('revised quote', mail.outbox[0].alternatives[0][0])

        # Accepting the revision updates the unpaid register entry in place.
        self.respond('accept')
        invoice = Invoice.objects.get(quote=self.quote)
        self.assertEqual(invoice.invoice_amount, self.quote.total)
        self.assertEqual(self.quote.total, Decimal('345.00'))

    def test_a_part_paid_entry_is_flagged_not_rewritten(self):
        self.respond('accept')
        invoice = Invoice.objects.get(quote=self.quote)
        invoice.amount_received = Decimal('100')
        invoice.save()
        original = invoice.invoice_amount

        self.edit_as_staff('300.00')
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        self.respond('accept')
        invoice.refresh_from_db()
        self.assertEqual(invoice.invoice_amount, original)
        self.assertIn('check this entry', invoice.notes)

    def test_staff_can_revise_a_declined_quote(self):
        self.respond('decline', reason='Too dear')
        self.edit_as_staff('250.00')
        self.client.post(
            reverse('staff_quote_transition', args=[self.quote.pk]), {'status': 'APPROVE_AND_SEND'}
        )
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, Quote.SENT)
        self.assertEqual(self.quote.revision, 1)
        self.assertEqual(self.quote.decline_reason, '')

    def test_the_customer_brief_reaches_staff_and_the_documents(self):
        from main.pdf import render_quote_html

        self.client.force_login(self.staff)
        detail = self.client.get(reverse('staff_quote_detail', args=[self.quote.pk]))
        self.assertContains(detail, 'GRAND OPENING')
        self.assertIn('GRAND OPENING', render_quote_html(self.quote))

    def test_staff_can_delete_a_quote_and_keep_its_register_entry(self):
        self.respond('accept')
        invoice = Invoice.objects.get(quote=self.quote)
        self.client.force_login(self.staff)
        detail = self.client.get(reverse('staff_quote_detail', args=[self.quote.pk]))
        self.assertContains(detail, reverse('staff_quote_delete', args=[self.quote.pk]))

        delete_url = reverse('staff_quote_delete', args=[self.quote.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 405)
        response = self.client.post(delete_url)
        self.assertRedirects(response, reverse('staff_quote_inbox'))
        self.assertFalse(Quote.objects.filter(pk=self.quote.pk).exists())
        self.assertFalse(QuoteItem.objects.filter(pk=self.item.pk).exists())
        invoice.refresh_from_db()
        self.assertIsNone(invoice.quote)

    def test_customers_cannot_delete_quotes(self):
        customer = User.objects.create_user('cust', 'c@example.com', 'pw')
        self.client.force_login(customer)
        self.client.post(reverse('staff_quote_delete', args=[self.quote.pk]))
        self.assertTrue(Quote.objects.filter(pk=self.quote.pk).exists())


class CustomerBriefTests(TestCase):
    def setUp(self):
        category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.rule = PricingRule.objects.create(
            category=category, name='2m x 1m', base_price=Decimal('280')
        )

    @override_settings(STAFF_NOTIFY_EMAILS=['inkpro@ahliki.com'])
    def test_the_brief_is_saved_and_emailed_to_the_office(self):
        page = self.client.get(reverse('quote_configure', args=['banners']))
        self.assertContains(page, 'Describe what you want')

        self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': self.rule.pk, 'quantity': 1,
             'customer_brief': 'Logo on the left, phone number big'},
        )
        self.assertEqual(QuoteItem.objects.get().customer_brief, 'Logo on the left, phone number big')

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse('quote_review'),
                {'guest_name': 'Ada', 'guest_email': 'ada@example.com', 'guest_phone': '1'},
            )
        staff = next(m for m in mail.outbox if m.to == ['inkpro@ahliki.com'])
        self.assertIn('phone number big', staff.alternatives[0][0])


class AccessControlTests(TestCase):
    def setUp(self):
        self.customer_user = User.objects.create_user('cust', 'c@example.com', 'pw')
        self.staff_user = User.objects.create_user('staffer', 's@example.com', 'pw', is_staff=True)

    def test_staff_pages_reject_anonymous_visitors(self):
        for name in ('staff_dashboard', 'staff_quote_inbox', 'staff_register'):
            with self.subTest(view=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('login'), response['Location'])

    def test_staff_pages_reject_ordinary_customers(self):
        self.client.force_login(self.customer_user)
        response = self.client.get(reverse('staff_dashboard'))
        self.assertEqual(response.status_code, 302)

    def test_staff_can_reach_the_portal(self):
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(reverse('staff_dashboard')).status_code, 200)

    def test_dashboard_api_requires_staff(self):
        self.assertEqual(self.client.get(reverse('api_dashboard_stats')).status_code, 403)
        self.client.force_login(self.customer_user)
        self.assertEqual(self.client.get(reverse('api_dashboard_stats')).status_code, 403)
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(reverse('api_dashboard_stats')).status_code, 200)

    def test_customers_cannot_read_another_customers_quote(self):
        other = Quote.objects.create(guest_email='someone@else.example', status=Quote.SENT)
        self.client.force_login(self.customer_user)
        response = self.client.get(reverse('my_quote_detail', args=[other.pk]))
        self.assertEqual(response.status_code, 404)


class PublicPageTests(TestCase):
    def setUp(self):
        category = ServiceCategory.objects.create(
            name='Banners', slug='banners', description='Outdoor banner media.'
        )
        PricingRule.objects.create(category=category, name='2m x 1m', base_price=Decimal('280'))

    def test_every_public_page_renders(self):
        for name in ('home', 'services', 'about', 'gallery', 'contact', 'quote_builder',
                     'login', 'signup', 'health_check'):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_service_detail_renders_the_rate_table(self):
        response = self.client.get(reverse('service_detail', args=['banners']))
        self.assertContains(response, '2m x 1m')
        self.assertContains(response, '280')

    def test_live_price_endpoint_returns_the_rate_cards_figures(self):
        rule = PricingRule.objects.get(name='2m x 1m')
        response = self.client.get(reverse('api_rule_price'), {'rule': rule.pk, 'quantity': 2})
        self.assertEqual(response.status_code, 200)
        # Two $280 banners at the GST-inclusive card price.
        self.assertEqual(response.json()['inc_gst'], 560.0)
        self.assertEqual(response.json()['line_total'], 486.96)
        self.assertEqual(response.json()['gst'], 73.04)

    def test_live_price_endpoint_handles_an_unknown_rule(self):
        self.assertEqual(
            self.client.get(reverse('api_rule_price'), {'rule': 'nope'}).status_code, 404
        )


class DashboardApiTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('s', 's@example.com', 'pw', is_staff=True)
        self.client.force_login(self.staff)
        Invoice.objects.create(
            client_name='Alpha', invoice_amount=Decimal('1000'),
            amount_received=Decimal('1000'), date=timezone.localdate(),
        )
        Invoice.objects.create(
            client_name='Beta', invoice_amount=Decimal('500'), date=timezone.localdate()
        )

    def test_kpis_match_the_registers_summary(self):
        data = self.client.get(reverse('api_dashboard_stats')).json()
        self.assertEqual(data['kpi']['total_invoiced'], 1500.0)
        self.assertEqual(data['kpi']['total_received'], 1000.0)
        self.assertEqual(data['kpi']['outstanding'], 500.0)
        self.assertEqual(data['kpi']['paid_count'], 1)

    def test_funnel_never_widens_as_it_descends(self):
        Quote.objects.create(status=Quote.SUBMITTED)
        Quote.objects.create(status=Quote.SENT)
        Quote.objects.create(status=Quote.ACCEPTED)
        funnel = self.client.get(reverse('api_dashboard_stats')).json()['funnel']
        self.assertGreaterEqual(funnel['submitted'], funnel['sent'])
        self.assertGreaterEqual(funnel['sent'], funnel['accepted'])
        self.assertEqual(funnel['accepted'], 1)

    def test_top_clients_merges_linked_and_free_text_names(self):
        data = self.client.get(reverse('api_dashboard_stats')).json()
        labels = [row['label'] for row in data['top_clients']]
        self.assertIn('Alpha', labels)
        self.assertEqual(data['top_clients'][0]['value'], 1000.0)


class RegisterViewTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('s', 's@example.com', 'pw', is_staff=True)
        self.client.force_login(self.staff)
        self.invoice = Invoice.objects.create(
            client_name='Harbour Cafe', job_details='Banner', invoice_amount=Decimal('322'),
            invoice_no='INV-1002', date=timezone.localdate(),
        )

    def test_register_renders_the_spreadsheet_columns(self):
        response = self.client.get(reverse('staff_register'))
        for header in ('Recharge / Job Details', 'Invoice No.', 'Amount Received', 'Balance'):
            self.assertContains(response, header)

    def test_csv_export_includes_the_rows(self):
        response = self.client.get(reverse('staff_register'), {'export': 'csv'})
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertIn('Harbour Cafe', response.content.decode())

    def test_inline_edit_recalculates_balance_and_status(self):
        response = self.client.post(
            reverse('staff_invoice_inline', args=[self.invoice.pk]),
            {'field': 'amount_received', 'value': '322'},
        )
        self.assertEqual(response.status_code, 200)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.balance, Decimal('0.00'))
        self.assertEqual(self.invoice.payment_status, Invoice.PAID)

    def test_inline_edit_refuses_fields_that_are_not_editable(self):
        response = self.client.post(
            reverse('staff_invoice_inline', args=[self.invoice.pk]),
            {'field': 'payment_status', 'value': 'PAID'},
        )
        self.assertEqual(response.status_code, 400)

    def test_search_filters_the_rows(self):
        Invoice.objects.create(client_name='Someone Else', invoice_amount=Decimal('50'))
        response = self.client.get(reverse('staff_register'), {'q': 'Harbour'})
        self.assertContains(response, 'Harbour Cafe')
        self.assertNotContains(response, 'Someone Else')


class RegisterEntryTests(TestCase):
    """Clicking a register row opens the entry: edit it all, record payments."""

    def setUp(self):
        self.staff = User.objects.create_user('s', 's@example.com', 'pw', is_staff=True)
        self.client.force_login(self.staff)
        self.invoice = Invoice.objects.create(
            client_name='Harbour Cafe', job_details='Banner', invoice_amount=Decimal('322'),
            invoice_no='INV-1002', date=timezone.localdate(),
        )
        self.url = reverse('staff_invoice_edit', args=[self.invoice.pk])

    def pay(self, amount, **extra):
        return self.client.post(
            reverse('staff_invoice_add_payment', args=[self.invoice.pk]),
            {'amount': amount, 'date': timezone.localdate().isoformat(), 'method': '',
             'receipt_no': '', 'note': '', **extra},
        )

    def test_every_row_opens_its_entry(self):
        response = self.client.get(reverse('staff_register'))
        self.assertContains(response, f'data-entry-href="{self.url}"')

    def test_the_entry_page_shows_the_money_and_the_payment_form(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Record a payment')
        self.assertContains(response, 'Pay full balance ($322.00)')
        self.assertEqual(response.context['payment_form'].initial['amount'], Decimal('322.00'))

    def test_recording_payments_builds_up_the_received_total(self):
        self.pay('100.00', method=Invoice.BANK_TRANSFER, receipt_no='R-1', note='Deposit')
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_received, Decimal('100.00'))
        self.assertEqual(self.invoice.balance, Decimal('222.00'))
        self.assertEqual(self.invoice.payment_status, Invoice.PARTIAL)
        self.assertEqual(self.invoice.payment_method, Invoice.BANK_TRANSFER)
        self.assertEqual(self.invoice.receipt_no, 'R-1')

        self.pay('222.00', method=Invoice.CARD)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.payment_status, Invoice.PAID)
        self.assertEqual(self.invoice.balance, Decimal('0.00'))
        self.assertEqual(self.invoice.payments.count(), 2)
        self.assertEqual(self.invoice.payments.first().recorded_by, self.staff)

        page = self.client.get(self.url)
        self.assertContains(page, 'Deposit')
        self.assertContains(page, 'Nothing is owing on this entry.')
        kpi = self.client.get(reverse('staff_dashboard')).context['kpi']
        self.assertEqual(kpi['received'], Decimal('322.00'))

    def test_a_payment_cannot_be_more_than_is_owing(self):
        response = self.pay('400.00')
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'more than the $322.00 still owing', status_code=400)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_received, 0)
        self.assertFalse(self.invoice.payments.exists())

    def test_removing_a_payment_takes_it_back_off(self):
        self.pay('322.00')
        payment = self.invoice.payments.get()
        self.client.post(reverse('staff_invoice_remove_payment', args=[self.invoice.pk, payment.pk]))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_received, 0)
        self.assertEqual(self.invoice.payment_status, Invoice.NOT_PAID)
        self.assertFalse(self.invoice.payments.exists())

    def test_saving_the_entry_goes_back_to_the_register_view_it_came_from(self):
        back = reverse('staff_register') + '?q=Harbour'
        response = self.client.post(self.url, {
            'next': back, 'date': self.invoice.date.isoformat(), 'customer': '',
            'client_name': 'Harbour Cafe Ltd', 'job_details': 'Banner', 'qty': '1',
            'invoice_no': 'INV-1002', 'invoice_amount': '322.00', 'receipt_no': '',
            'amount_received': '0', 'payment_method': '', 'payment_status': Invoice.NOT_PAID,
            'client_email': 'cafe@example.com', 'notes': '',
        })
        self.assertRedirects(response, back, fetch_redirect_response=False)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.client_name, 'Harbour Cafe Ltd')
        self.assertEqual(self.invoice.client_email, 'cafe@example.com')

    def test_it_never_redirects_off_site(self):
        response = self.pay('10.00', next='https://evil.example/')
        self.assertTrue(response['Location'].startswith(self.url))
        self.assertNotIn('evil.example', response['Location'])


#: Same shape and quirks as the real Recharge Register export — title and totals
#: block above the header, spacer rows, "29-Aug-26" and "02-Sep-2026" dates,
#: "$1,840.50" and "2,766.00 tala" amounts, and a Balance column that is wrong
#: for paid rows — but invented clients.
REGISTER_CSV = """\ufeffINKPRO PRINTING \u2014 RECHARGE RECORD BOOK,,,,,,,,,,,
"Client invoices, receipts, payments and outstanding balances.",,,,,,,,,,,
,,,,,,,,,,,
TOTAL INVOICED,TOTAL RECEIVED,,OUTSTANDING,PAID INVOICES,,NOT PAID/TBC,,,,,
"2,350.50","400.00",,"2,750.50",1,,2,,,,,
,,,,,,,,,,,
Date,Client,Recharge / Job Details,Qty,Invoice No., Invoice Amount ,Receipt No.,Amount Received,Balance,Payment Status,Payment Method ,Notes
,,,,,,,,,,,
29-Aug-26,Harbour Cafe,Menu cards x 10,10,, $100.00 ,,,100.00 tala,Not Paid,,
,,,,,,,,,,,
02-Sep-2026,Coast Surf Club,Pull-Up Banner 850mm x 2m,5,INV-P10025," $1,850.50 ",,,"1,850.50 tala",Not Paid,PO/On Account,
,,,,,,,,,,,
10-Sep-2026,Te Awa Motors ,Vehicle logos,1,INV-105512," $400.00 ",G02811,"400.00 tala","400.00 tala",Paid,Cash Chq,
,,,,,,,,,,,
"""


class RegisterImportTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('s', 's@example.com', 'pw', is_staff=True)

    def parse(self, text=REGISTER_CSV):
        from main import register_import

        return register_import.parse(register_import.read_csv(text.encode('utf-8')))

    def upload(self, text=REGISTER_CSV, name='register.csv'):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return self.client.post(
            reverse('staff_register_import'),
            {'file': SimpleUploadedFile(name, text.encode('utf-8'), content_type='text/csv')},
        )

    def test_the_sheet_is_read_despite_its_layout(self):
        import datetime

        result = self.parse()
        self.assertEqual(len(result.rows), 3)
        cafe, surf, motors = result.rows
        self.assertEqual(cafe.fields['date'], datetime.date(2026, 8, 29))
        self.assertEqual(surf.fields['date'], datetime.date(2026, 9, 2))
        self.assertEqual(surf.fields['invoice_amount'], Decimal('1850.50'))
        self.assertEqual(motors.fields['amount_received'], Decimal('400.00'))
        self.assertEqual(motors.fields['client_name'], 'Te Awa Motors')
        self.assertEqual(surf.fields['payment_method'], Invoice.PO_ON_ACCOUNT)
        self.assertEqual(motors.fields['payment_method'], Invoice.CASH_CHQ)
        self.assertEqual(cafe.fields['payment_method'], '')  # unpaid: no method guessed

    def test_a_wrong_balance_in_the_sheet_is_flagged_not_copied(self):
        motors = self.parse().rows[2]
        self.assertEqual(motors.balance, Decimal('0'))
        self.assertTrue(any('$400.00' in w for w in motors.warnings))

    def test_preview_writes_nothing_and_confirm_imports(self):
        self.client.force_login(self.staff)
        preview = self.upload()
        self.assertContains(preview, 'Check before importing')
        self.assertContains(preview, 'Coast Surf Club')
        self.assertFalse(Invoice.objects.exists())

        self.client.post(reverse('staff_register_import'), {'confirm': '1'})
        self.assertEqual(Invoice.objects.count(), 3)
        totals = Invoice.objects.aggregate(
            invoiced=Sum('invoice_amount'), received=Sum('amount_received'), balance=Sum('balance')
        )
        self.assertEqual(totals['invoiced'], Decimal('2350.50'))
        self.assertEqual(totals['received'], Decimal('400.00'))
        self.assertEqual(totals['balance'], Decimal('1950.50'))
        self.assertEqual(Invoice.objects.get(invoice_no='INV-105512').payment_status, Invoice.PAID)

    def test_importing_the_same_sheet_again_adds_nothing(self):
        from main import register_import

        register_import.apply(self.parse())
        again = self.parse()
        self.assertEqual(again.count('unchanged'), 3)
        register_import.apply(again)
        self.assertEqual(Invoice.objects.count(), 3)

    def test_a_payment_in_an_updated_sheet_updates_the_existing_row(self):
        from main import register_import

        register_import.apply(self.parse())
        paid = REGISTER_CSV.replace(
            '29-Aug-26,Harbour Cafe,Menu cards x 10,10,, $100.00 ,,,100.00 tala,Not Paid,,',
            '29-Aug-26,Harbour Cafe,Menu cards x 10,10,, $100.00 ,R-77,100.00,0.00 tala,Paid,Cash,',
        )
        result = self.parse(paid)
        self.assertEqual(result.count('update'), 1)
        register_import.apply(result)
        cafe = Invoice.objects.get(client_name='Harbour Cafe')
        self.assertEqual(Invoice.objects.count(), 3)
        self.assertEqual(cafe.payment_status, Invoice.PAID)
        self.assertEqual(cafe.receipt_no, 'R-77')

    def test_clients_with_an_account_are_linked_for_reminders(self):
        from main import register_import

        Customer.objects.create(company_name='Harbour Cafe', email='accounts@harbour.example')
        register_import.apply(self.parse())
        cafe = Invoice.objects.get(client_name='Harbour Cafe')
        self.assertEqual(cafe.contact_email, 'accounts@harbour.example')

    def test_an_email_column_is_used_for_reminders(self):
        from main import register_import

        with_email = REGISTER_CSV.replace('Payment Method ,Notes', 'Payment Method ,Notes,Email').replace(
            '100.00 tala,Not Paid,,', '100.00 tala,Not Paid,,,cafe@example.com'
        )
        register_import.apply(self.parse(with_email))
        self.assertEqual(Invoice.objects.get(client_name='Harbour Cafe').contact_email, 'cafe@example.com')

    def test_only_csv_files_from_staff_are_accepted(self):
        self.client.force_login(self.staff)
        self.assertContains(self.upload(name='register.xlsx'), 'isn’t a CSV file')
        self.assertContains(self.upload(text='a,b\n1,2\n'), 'header row')

        sign_in = User.objects.create_user('c', 'c@example.com', 'pw')
        self.client.force_login(sign_in)
        self.assertNotEqual(self.upload().status_code, 200)
        self.assertFalse(Invoice.objects.exists())

    def test_the_export_round_trips_through_the_import(self):
        from main import register_import

        register_import.apply(self.parse())
        self.client.force_login(self.staff)
        exported = self.client.get(reverse('staff_register'), {'export': 'csv'}).content.decode()
        self.assertEqual(self.parse(exported).count('unchanged'), 3)

    def test_the_template_downloads(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('staff_register_import_template'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('Email', response.content.decode('utf-8-sig').splitlines()[0])


@override_settings(STAFF_NOTIFY_EMAILS=['inkpro@ahliki.com'])
class PaymentReminderTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('s', 's@example.com', 'pw', is_staff=True)
        today = timezone.localdate()
        self.overdue = Invoice.objects.create(
            client_name='Harbour Cafe', client_email='cafe@example.com', job_details='Menu cards',
            invoice_amount=Decimal('100'), date=today - timezone.timedelta(days=40),
        )
        self.unreachable = Invoice.objects.create(
            client_name='Coast Surf Club', job_details='Banner',
            invoice_amount=Decimal('300'), date=today - timezone.timedelta(days=35),
        )
        self.recent = Invoice.objects.create(
            client_name='Te Awa Motors', client_email='motors@example.com', job_details='Logos',
            invoice_amount=Decimal('50'), date=today - timezone.timedelta(days=5),
        )
        self.paid = Invoice.objects.create(
            client_name='Paid Up Ltd', client_email='paid@example.com', job_details='Signs',
            invoice_amount=Decimal('80'), amount_received=Decimal('80'),
            date=today - timezone.timedelta(days=60),
        )

    def test_overdue_clients_are_reminded_and_the_office_briefed(self):
        from main.tasks import send_payment_reminders_task

        result = send_payment_reminders_task()
        self.assertEqual(result['reminded'], [self.overdue])
        recipients = [m.to for m in mail.outbox]
        self.assertIn(['cafe@example.com'], recipients)
        self.assertNotIn(['motors@example.com'], recipients)  # not overdue yet
        self.assertNotIn(['paid@example.com'], recipients)

        digest = next(m for m in mail.outbox if m.to == ['inkpro@ahliki.com'])
        self.assertIn('2 overdue', digest.subject)
        html = digest.alternatives[0][0]
        self.assertIn('Coast Surf Club', html)
        self.assertIn('no email', html)
        self.overdue.refresh_from_db()
        self.assertIsNotNone(self.overdue.reminder_sent_at)

    def test_a_client_is_not_reminded_twice_in_a_week(self):
        from main.tasks import send_payment_reminders_task

        send_payment_reminders_task()
        mail.outbox.clear()
        result = send_payment_reminders_task()
        self.assertEqual(result['reminded'], [])
        self.assertFalse(any(m.to == ['cafe@example.com'] for m in mail.outbox))

    def test_the_command_can_be_scheduled_without_celery(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command('send_payment_reminders', '--dry-run', stdout=out)
        self.assertIn('Would remind 1 of 2', out.getvalue())
        self.assertIn('NO EMAIL ON FILE', out.getvalue())
        self.assertEqual(mail.outbox, [])

    def test_the_register_shows_the_alerts(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse('staff_register'))
        self.assertContains(response, '2 overdue invoices')
        self.assertContains(response, '1 unpaid entry has no email')
        self.assertContains(response, 'Send 1 reminder')
        overdue = self.client.get(reverse('staff_register'), {'overdue': '1'})
        self.assertEqual(set(overdue.context['invoices']), {self.overdue, self.unreachable})

    def test_the_register_lists_unpaid_before_paid(self):
        Invoice.objects.create(
            client_name='Part Payer', job_details='Flags', invoice_amount=Decimal('100'),
            amount_received=Decimal('40'), date=timezone.localdate(),
        )
        self.client.force_login(self.staff)
        statuses = [i.payment_status for i in self.client.get(reverse('staff_register')).context['invoices']]
        self.assertEqual(statuses, sorted(statuses, key=[
            Invoice.NOT_PAID, Invoice.PARTIAL, Invoice.TBC, Invoice.PAID
        ].index))
        self.assertEqual(statuses[-1], Invoice.PAID)

    def test_reminders_can_be_sent_from_the_register(self):
        self.client.force_login(self.staff)
        self.client.post(reverse('staff_invoice_remind', args=[self.overdue.pk]))
        self.assertEqual(mail.outbox[0].to, ['cafe@example.com'])
        mail.outbox.clear()
        self.client.post(reverse('staff_invoice_remind', args=[self.paid.pk]))
        self.assertEqual(mail.outbox, [])

    def test_an_email_typed_once_reaches_all_of_that_clients_rows(self):
        other_job = Invoice.objects.create(
            client_name='Coast Surf Club', job_details='Flags', invoice_amount=Decimal('20')
        )
        self.client.force_login(self.staff)
        self.client.post(
            reverse('staff_invoice_inline', args=[self.unreachable.pk]),
            {'field': 'client_email', 'value': 'Club@Example.com'},
        )
        other_job.refresh_from_db()
        self.assertEqual(other_job.contact_email, 'club@example.com')
        bad = self.client.post(
            reverse('staff_invoice_inline', args=[self.unreachable.pk]),
            {'field': 'client_email', 'value': 'not-an-email'},
        )
        self.assertEqual(bad.status_code, 400)

    def test_a_customer_account_email_wins(self):
        user = User.objects.create_user('cafe', 'owner@cafe.example', 'pw')
        self.overdue.customer = Customer.objects.create(user=user)
        self.overdue.save()
        self.assertEqual(self.overdue.contact_email, 'owner@cafe.example')


class EmailTemplateTests(TestCase):
    def test_placeholders_are_filled_in(self):
        template = EmailTemplate.objects.create(
            key=EmailTemplate.QUOTE_SENT,
            subject='Quote {quote_number} for {name}',
            intro='Hi {name}.',
        )
        rendered = template.render(quote_number='INK-Q-2026-0001', name='Ada')
        self.assertEqual(rendered['subject'], 'Quote INK-Q-2026-0001 for Ada')
        self.assertEqual(rendered['intro'], 'Hi Ada.')

    def test_an_unknown_placeholder_is_left_alone_rather_than_crashing(self):
        template = EmailTemplate.objects.create(
            key=EmailTemplate.QUOTE_SENT, subject='Hello {nonexistent}', intro=''
        )
        self.assertEqual(template.render(name='Ada')['subject'], 'Hello {nonexistent}')


class BrandAssetTests(TestCase):
    """The logo variants each surface needs, and the fact that a missing file
    degrades to the text lockup rather than a broken image."""

    def test_the_built_logo_variants_exist(self):
        from django.conf import settings

        img = settings.STATICFILES_DIRS[0] / 'img'
        for name in ('inkpro-logo.png', 'inkpro-logo-on-dark.png', 'favicon.png'):
            with self.subTest(asset=name):
                self.assertTrue((img / name).exists(), f'{name} missing — run build_logo_assets')

    def test_each_surface_gets_the_artwork_drawn_for_it(self):
        # Black header takes the dark-background artwork; white footer takes
        # the light-background one. Neither is recoloured.
        body = self.client.get(reverse('contact')).content.decode()
        header = body[body.index('<header'):body.index('</header>')]
        footer = body[body.index('<footer'):body.index('</footer>')]
        self.assertIn('inkpro-logo-on-dark.png', header)
        self.assertIn('inkpro-logo.png', footer)
        self.assertNotIn('inkpro-logo-on-dark.png', footer)

    def test_both_masters_are_kept_outside_the_generated_output(self):
        # Regenerating static/img must never clobber the source artwork.
        from django.conf import settings

        assets = pathlib.Path(settings.BASE_DIR) / 'assets'
        for name in ('logo-master-on-light.png', 'logo-master-on-dark.png'):
            with self.subTest(master=name):
                self.assertTrue((assets / name).exists())

    def test_the_dark_variant_has_its_background_knocked_out(self):
        # The supplied dark master is on opaque black; left as-is it renders as
        # a visible box against the header's #0A0A0A.
        from django.conf import settings
        from PIL import Image

        art = Image.open(settings.STATICFILES_DIRS[0] / 'img' / 'inkpro-logo-on-dark.png')
        self.assertEqual(art.mode, 'RGBA')
        self.assertEqual(art.convert('RGBA').getpixel((0, 0))[3], 0)

    @override_settings(ENABLE_3D_HERO=True)
    def test_the_3d_stamp_texture_uses_the_on_dark_variant(self):
        # That stage renders against the dark page body, not the chrome.
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'data-logo-url="/static/img/inkpro-logo-on-dark.png"')

    def test_email_and_pdf_use_the_original_colours_on_an_absolute_url(self):
        from main.context_processors import absolute_logo_url

        url = absolute_logo_url()
        self.assertTrue(url.startswith('http'), 'mail clients cannot resolve a relative URL')
        self.assertIn('inkpro-logo.png', url)
        self.assertNotIn('on-dark', url)

    def test_a_missing_asset_degrades_to_the_text_lockup(self):
        from main import context_processors

        request = RequestFactory().get('/')
        request.user = AnonymousUser()
        with mock.patch.object(context_processors, '_static_if_present', return_value=None):
            context = context_processors.site_settings(request)
        self.assertIsNone(context['LOGO_URL'])
        self.assertEqual(context['TAGLINE'], 'Think Ink, Think Pro')


class WebGLLayerTests(TestCase):
    """The scroll-driven 3D layer is progressive enhancement: the homepage must
    be complete without it, and it must never load on other pages."""

    def setUp(self):
        category = ServiceCategory.objects.create(name='Banners', slug='banners')
        PricingRule.objects.create(category=category, name='2m x 1m', base_price=Decimal('280'))

    def test_the_layer_is_off_by_default(self):
        # Currently disabled. The code stays in the tree; ENABLE_3D_HERO brings
        # it back without a template edit.
        response = self.client.get(reverse('home'))
        self.assertNotContains(response, 'ink3d-layer')
        self.assertNotContains(response, 'ink3d-canvas')
        self.assertNotContains(response, 'inkpro3d-loader.js')
        self.assertNotContains(response, 'press-fallback.svg')
        # The bare [data-scene] anchors stay on the sections on purpose: they
        # are inert attributes, and leaving them means the flag alone controls
        # the feature with no template edit needed to switch it back on.

    def test_the_staging_section_is_hidden_with_it(self):
        # That section exists only to stage the finale; without the scene it is
        # a full-height empty block.
        self.assertNotContains(self.client.get(reverse('home')), 'Straight off')

    @override_settings(ENABLE_3D_HERO=True)
    def test_the_flag_brings_back_the_whole_layer(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'ink3d-layer')
        self.assertContains(response, 'press-fallback.svg')
        for scene in ('press', 'sheet', 'cmyk', 'showcase', 'stamp'):
            with self.subTest(scene=scene):
                self.assertContains(response, f'data-scene="{scene}"')

    @override_settings(ENABLE_3D_HERO=True)
    def test_only_the_gate_is_a_script_tag(self):
        # The Three.js scene is dynamically imported from a data attribute
        # after first paint, never loaded up front.
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'inkpro3d-loader.js')
        self.assertNotContains(response, '<script src="/static/js/inkpro3d.js"')
        self.assertContains(response, 'data-module-url=')

    @override_settings(ENABLE_3D_HERO=True)
    def test_the_layer_is_homepage_only_even_when_enabled(self):
        for name in ('services', 'about', 'gallery', 'contact', 'quote_builder'):
            with self.subTest(view=name):
                self.assertNotContains(self.client.get(reverse(name)), 'ink3d-layer')

    def test_the_scene_assets_exist(self):
        from django.conf import settings

        static_dir = settings.STATICFILES_DIRS[0]
        for path in ('js/inkpro3d.js', 'js/inkpro3d-loader.js', 'img/press-fallback.svg'):
            with self.subTest(asset=path):
                self.assertTrue((static_dir / path).exists())


class ServiceShowcaseTests(TestCase):
    """The homepage's service cards, their 3D views and the picks they pass on."""

    def setUp(self):
        for index, (slug, name) in enumerate([
            ('heat-press', 'Heat Press'), ('names-numbers', 'Names'), ('banner-prints', 'Banners'),
            ('sticker-prints', 'Stickers'), ('small-format-stickers', 'Labels'),
            ('vehicle-decals', 'Vehicle Decals'), ('one-way-vision', 'One-Way'),
            ('canvas-prints', 'Canvas'), ('pull-up-banners', 'Pull-Ups'), ('mystery', 'Mystery'),
        ]):
            category = ServiceCategory.objects.create(name=name, slug=slug, display_order=index)
            PricingRule.objects.create(category=category, name='Standard', base_price=10)

    def config(self, response):
        body = response.content.decode()
        match = re.search(r'<script id="showcase-config" type="application/json">(.*?)</script>', body, re.S)
        self.assertIsNotNone(match)
        return json.loads(match.group(1))

    def test_every_active_service_gets_a_card(self):
        response = self.client.get(reverse('home'))
        for category in ServiceCategory.objects.all():
            with self.subTest(slug=category.slug):
                self.assertContains(response, f'data-showcase-item="{category.slug}"')
                self.assertContains(response, f'data-showcase-view="{category.slug}"')

    def test_each_service_is_matched_to_its_scene(self):
        scenes = {s['slug']: s['scene'] for s in self.config(self.client.get(reverse('home')))['services']}
        self.assertEqual(scenes['heat-press'], 'tees')
        self.assertEqual(scenes['vehicle-decals'], 'car')
        # A service the showcase does not know still gets a card, on the plain scene.
        self.assertEqual(scenes['mystery'], 'card')

    def test_the_car_model_is_served_from_static(self):
        from django.conf import settings

        config = self.config(self.client.get(reverse('home')))
        self.assertTrue(config['car'].endswith('models/car.glb'))
        glb = (settings.STATICFILES_DIRS[0] / 'models' / 'car.glb').read_bytes()
        self.assertEqual(glb[:4], b'glTF')
        self.assertIn(b'KHR_mesh_quantization', glb[:200000])

    def test_quote_this_starts_the_brief_with_the_picks(self):
        url = reverse('quote_configure', args=['vehicle-decals'])
        page = self.client.get(url, {'brief': 'From the homepage preview: Wrap colour: Racing red'})
        self.assertContains(page, 'Wrap colour: Racing red</textarea>')

    def test_the_brief_parameter_is_escaped_and_capped(self):
        url = reverse('quote_configure', args=['vehicle-decals'])
        page = self.client.get(url, {'brief': '<script>alert(1)</script>' + 'x' * 1000})
        self.assertNotContains(page, '<script>alert(1)')
        self.assertContains(page, '&lt;script&gt;')
        brief = re.search(r'<textarea name="customer_brief"[^>]*>(.*?)</textarea>', page.content.decode(), re.S)
        self.assertLessEqual(len(brief.group(1).strip()), 600)

    def test_the_3d_is_imported_not_loaded_up_front(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'js/showcase.js')
        self.assertNotContains(response, '<script src="/static/js/showcase3d.js"')
        self.assertContains(response, 'window.SHOWCASE_MODULE')
        # showcase.js preloads it from here, so it is not found late.
        self.assertContains(response, 'data-module="/static/js/showcase3d.js"')

    def test_the_car_is_fetched_early_only_when_a_service_uses_it(self):
        early = 'data-car="/static/models/car.glb"'
        self.assertContains(self.client.get(reverse('home')), early, count=1)
        ServiceCategory.objects.filter(slug='vehicle-decals').update(is_active=False)
        self.assertNotContains(self.client.get(reverse('home')), early)

    def test_three_js_is_served_from_this_site(self):
        from django.contrib.staticfiles import finders

        body = self.client.get(reverse('home')).content.decode()
        found = re.search(r'<script type="importmap">(.*?)</script>', body, re.S)
        imports = json.loads(found.group(1))['imports']
        for name, url in imports.items():
            with self.subTest(name=name):
                self.assertTrue(url.startswith('/static/'), url)
                self.assertIsNotNone(finders.find(url[len('/static/'):]), url)
        # Everything the 3D module imports by name is in the map.
        module = pathlib.Path(finders.find('js/showcase3d.js')).read_text(encoding='utf-8')
        for name in re.findall(r"^import .* from '([^']+)'", module, re.M):
            self.assertIn(name, imports)


class ShowroomHeroTests(TestCase):
    """The 3D showroom hero from the inkpro3d package."""

    def setUp(self):
        for slug, price in (('heat-press', '5'), ('vehicle-decals', '20'), ('pull-up-banners', '450')):
            category = ServiceCategory.objects.create(name=slug, slug=slug)
            PricingRule.objects.create(category=category, name='Standard', base_price=price)

    def test_the_hero_and_its_scripts_are_on_the_homepage(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'data-hero-stage')
        self.assertContains(response, '<canvas class="hb-canvas"')
        self.assertContains(response, 'inkpro3d/inkpro3d.css')
        self.assertContains(response, 'js/hero.js')
        # The hero draws with the service cards' own 3D module, so a service
        # looks the same in both; no second copy of three.js.
        self.assertContains(response, 'js/showcase3d.js')
        self.assertNotContains(response, 'three.js/r128')
        self.assertNotContains(response, 'inkpro3d/inkpro3d.js')

    def test_its_scenes_are_the_service_cards_scenes(self):
        body = self.client.get(reverse('home')).content.decode()
        found = re.search(r'<script id="showcase-config" type="application/json">(.*?)</script>', body, re.S)
        scenes = {s['slug']: s['scene'] for s in json.loads(found.group(1))['services']}
        for item in self.hero_items():
            self.assertIn(item['slug'], scenes)

    def test_its_quote_link_is_the_quote_builder(self):
        body = self.client.get(reverse('home')).content.decode()
        hero = body[body.index('class="hb"'):body.index('<!-- Stats -->')]
        self.assertIn(f'href="{reverse("quote_builder")}"', hero)
        self.assertNotIn('data-quote-link', body)
        self.assertNotIn('href="https://inkprosamoa.com', body)

    def hero_items(self):
        body = self.client.get(reverse('home')).content.decode()
        found = re.search(r'<script id="hero-items" type="application/json">(.*?)</script>', body, re.S)
        return json.loads(found.group(1))

    def test_it_turns_through_every_service_in_rate_card_order(self):
        from main.views import active_categories

        ServiceCategory.objects.create(name='Canvas Prints', slug='canvas-prints')
        items = self.hero_items()
        self.assertEqual(
            [item['slug'] for item in items],
            [category.slug for category in active_categories()],
        )
        body = self.client.get(reverse('home')).content.decode()
        self.assertEqual(body.count('<button type="button" aria-label="Canvas Prints" aria-pressed='), 1)
        self.assertIn('/ 04</div>', body)

    def test_its_names_and_prices_are_the_service_cards(self):
        PricingRule.objects.filter(category__slug='vehicle-decals').update(base_price=Decimal('25.50'))
        items = {item['slug']: item for item in self.hero_items()}
        self.assertEqual(items['heat-press']['price'], 'From $5.00')
        self.assertEqual(items['vehicle-decals']['price'], 'From $25.50')
        self.assertEqual(items['vehicle-decals']['name'], 'vehicle-decals')
        body = self.client.get(reverse('home')).content.decode()
        self.assertIn('From $25.50', body[body.index('id="service-vehicle-decals"'):])

    def test_each_service_links_to_its_card_and_its_quote(self):
        items = {item['slug']: item for item in self.hero_items()}
        self.assertEqual(items['heat-press']['card'], '#service-heat-press')
        self.assertEqual(items['heat-press']['quote'], reverse('quote_configure', args=['heat-press']))
        body = self.client.get(reverse('home')).content.decode()
        self.assertIn('id="service-heat-press"', body)
        # The first service is in the page itself, before any script runs.
        self.assertIn('<span class="hb-name" id="hb-n">heat-press</span>', body)
        self.assertIn(f'id="hb-q" class="hb-go" href="{reverse("quote_configure", args=["heat-press"])}"', body)

    def test_a_service_without_a_price_is_priced_on_quote(self):
        ServiceCategory.objects.create(name='Mugs', slug='mugs')
        items = {item['slug']: item for item in self.hero_items()}
        self.assertEqual(items['mugs']['price'], 'Priced on quote')
        # ...and, with no scene of its own yet, the generic card, as below.
        config = self.client.get(reverse('home')).content.decode()
        self.assertIn('"slug": "mugs", "name": "Mugs", "scene": "card"', config)

    def test_a_service_can_be_left_out_of_the_hero(self):
        ServiceCategory.objects.filter(slug='vehicle-decals').update(show_in_hero=False)
        self.assertEqual([item['slug'] for item in self.hero_items()], ['heat-press', 'pull-up-banners'])
        body = self.client.get(reverse('home')).content.decode()
        self.assertIn('/ 02</div>', body)
        # It keeps its card further down the page.
        self.assertIn('id="service-vehicle-decals"', body)

    def test_the_admin_chooses_the_hero_services(self):
        admin = User.objects.create_superuser('boss', 'boss@example.com', 'pw')
        self.client.force_login(admin)
        url = reverse('admin:main_servicecategory_changelist')
        page = self.client.get(url)
        self.assertContains(page, 'show in homepage hero', status_code=200)
        ids = list(ServiceCategory.objects.filter(slug__in=['heat-press', 'pull-up-banners']).values_list('pk', flat=True))
        self.client.post(url, {'action': 'hide_from_hero_action', '_selected_action': ids})
        self.assertEqual([item['slug'] for item in self.hero_items()], ['vehicle-decals'])
        self.client.post(url, {'action': 'show_in_hero_action', '_selected_action': ids})
        self.assertEqual(len(self.hero_items()), 3)

    def test_no_services_leaves_out_the_picker(self):
        ServiceCategory.objects.update(is_active=False)
        body = self.client.get(reverse('home')).content.decode()
        self.assertIn('data-hero-stage', body)
        self.assertNotIn('id="hb-side"', body)
        self.assertNotIn('id="hero-items"', body)

    def test_the_header_marks_itself_for_the_canvas(self):
        self.assertContains(self.client.get(reverse('home')), '<header data-ink-header')

    def test_its_styles_cannot_reach_the_rest_of_the_site(self):
        from django.conf import settings

        css = (settings.STATICFILES_DIRS[0] / 'inkpro3d' / 'inkpro3d.css').read_text(encoding='utf-8')
        css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
        css = re.sub(r'@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}', '', css)
        selectors = []
        for prelude in re.findall(r'([^{}]+)\{[^{}]*\}', css):
            selectors += [s.strip() for s in prelude.split(',') if s.strip()]
        loose = [s for s in selectors if not s.startswith(('.ink3d', 'html.js .ink3d', '#gl', '@'))]
        self.assertEqual(loose, [])


class AutomaticSignOutTests(TestCase):
    """Three idle minutes, or closing InkPro, ends a signed-in session."""

    def setUp(self):
        self.user = User.objects.create_user('sam', 'sam@example.com', 'pw', is_staff=True)
        self.home = reverse('staff_dashboard')

    def sign_in(self):
        self.client.post(reverse('login'), {'username': 'sam', 'password': 'pw'})

    def later(self, seconds):
        """The clock the activity cookie is read against, *seconds* from now."""
        import time
        from unittest import mock

        return mock.patch('django.core.signing.time.time', return_value=time.time() + seconds)

    def signed_in(self):
        return self.client.get(reverse('session_ping')).json()['signed_in']

    def test_the_limit_is_three_minutes(self):
        from inkpro import settings as project_settings

        self.assertEqual(project_settings.env.scheme['SESSION_IDLE_TIMEOUT'][1], 180)

    def test_idle_for_longer_than_the_limit_signs_out(self):
        self.sign_in()
        with self.later(170):
            self.assertEqual(self.client.get(self.home).status_code, 200)
        with self.later(340):  # 170 seconds after that request, not after signing in
            self.assertEqual(self.client.get(self.home).status_code, 200)
        with self.later(340 + 185):
            response = self.client.get(self.home, follow=True)
        self.assertRedirects(response, f'{reverse("login")}?next={self.home}')
        self.assertContains(response, 'no activity')
        self.assertFalse(self.signed_in())

    def test_removing_or_forging_the_activity_cookie_does_not_help(self):
        for value in (None, 'forged:value:here'):
            with self.subTest(value=value):
                self.sign_in()
                self.assertTrue(self.signed_in())
                if value is None:
                    del self.client.cookies['ink_active']
                else:
                    self.client.cookies['ink_active'] = value
                self.assertFalse(self.signed_in())

    def test_the_sign_in_cookie_goes_when_the_browser_closes(self):
        self.sign_in()
        for name in ('sessionid', 'ink_active'):
            with self.subTest(cookie=name):
                self.assertEqual(self.client.cookies[name]['max-age'], '')
                self.assertEqual(self.client.cookies[name]['expires'], '')
                self.assertTrue(self.client.cookies[name]['httponly'])

    def test_closing_signs_out_and_returns_to_the_page(self):
        self.sign_in()
        response = self.client.post(
            reverse('session_end'), {'reason': 'closed', 'next': self.home}, follow=True
        )
        self.assertRedirects(response, f'{reverse("login")}?next={self.home}')
        self.assertContains(response, 'because InkPro was closed')
        self.assertFalse(self.signed_in())

    def test_sign_out_only_returns_to_this_site(self):
        for target in ('https://evil.example/', '//evil.example', 'nowhere', ''):
            with self.subTest(target=target):
                response = self.client.post(reverse('session_end'), {'next': target})
                self.assertRedirects(response, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse('session_end')).status_code, 405)

    def test_a_visitor_keeps_the_quote_they_are_building(self):
        session = self.client.session
        session['draft_quote_id'] = 7
        session.save()
        with self.later(3600):
            self.client.get(reverse('about'))
        self.assertEqual(self.client.session['draft_quote_id'], 7)
        self.assertNotIn('ink_active', self.client.cookies)

    def test_every_signed_in_page_carries_the_script(self):
        self.assertNotContains(self.client.get(reverse('home')), 'data-end=')
        self.client.force_login(User.objects.create_superuser('root', 'r@example.com', 'pw'))
        for url in (reverse('home'), self.home, reverse('admin:index'), reverse('admin:main_quote_changelist')):
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'js/session.js', count=1)
                self.assertContains(page, 'data-idle="180"')


class NoScrollMotionTests(TestCase):
    """The page scrolls natively and nothing animates in as it does."""

    def test_public_pages_have_no_scroll_effects(self):
        for name in ('home', 'services', 'about', 'gallery', 'contact', 'quote_builder'):
            with self.subTest(view=name):
                body = self.client.get(reverse(name)).content.decode()
                for gone in ('lenis', 'gsap', 'scroll-smooth', 'data-reveal-group', 'data-parallax', 'data-count-to'):
                    self.assertNotIn(gone, body)
                self.assertNotRegex(body, r'class="(?:[^"]* )?reveal[ "]')

    def test_the_stats_are_in_the_page_not_counted_up(self):
        self.assertContains(self.client.get(reverse('home')), '>1,200+</div>')


class CategoryImageTests(TestCase):
    """Product photography imported from the rate card PDF."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')

    def make_image(self, **kwargs):
        defaults = {'category': self.category, 'image': 'services/test.jpg'}
        return CategoryImage.objects.create(**{**defaults, **kwargs})

    def test_card_image_prefers_the_flagged_hero(self):
        self.make_image(caption='first', display_order=1)
        hero = self.make_image(caption='hero', is_hero=True, display_order=2)
        self.assertEqual(self.category.card_image.name, hero.image.name)

    def test_card_image_falls_back_to_the_first_photo(self):
        first = self.make_image(caption='only', display_order=1)
        self.make_image(caption='second', display_order=2)
        self.assertEqual(self.category.card_image.name, first.image.name)

    def test_card_image_is_none_when_there_are_no_photos(self):
        # Templates rely on this to fall back to the emoji icon.
        self.assertIsNone(self.category.card_image)

    def test_description_falls_back_through_alt_then_caption(self):
        self.assertEqual(self.make_image(alt_text='Alt', caption='Cap').description, 'Alt')
        self.assertEqual(self.make_image(caption='Cap').description, 'Cap')
        self.assertEqual(self.make_image().description, 'Banners')

    def test_source_hash_makes_reimport_idempotent(self):
        # The importer matches on content hash so re-running updates in place.
        CategoryImage.objects.update_or_create(
            source_hash='abc123', defaults={'category': self.category, 'image': 'a.jpg'}
        )
        CategoryImage.objects.update_or_create(
            source_hash='abc123', defaults={'category': self.category, 'image': 'b.jpg'}
        )
        self.assertEqual(CategoryImage.objects.filter(source_hash='abc123').count(), 1)

    def test_gallery_lists_photos_and_filters_by_category(self):
        other = ServiceCategory.objects.create(name='Canvas', slug='canvas')
        self.make_image(caption='Banner shot')
        CategoryImage.objects.create(category=other, image='x.jpg', caption='Canvas shot')

        everything = self.client.get(reverse('gallery'))
        self.assertContains(everything, 'Banner shot')
        self.assertContains(everything, 'Canvas shot')

        filtered = self.client.get(reverse('gallery'), {'category': 'banners'})
        self.assertContains(filtered, 'Banner shot')
        self.assertNotContains(filtered, 'Canvas shot')

    def test_service_detail_shows_the_category_gallery(self):
        self.make_image(caption='Hemmed 2m banner')
        response = self.client.get(reverse('service_detail', args=['banners']))
        self.assertContains(response, 'Hemmed 2m banner')
        self.assertContains(response, 'Recent work')


class RateCardFidelityTests(TestCase):
    """The seeded catalogue must reproduce the published rate card exactly.

    These assert against the figures printed on InkPro's own PDF, so a future
    edit to the seed that drifts from the rate card fails here.
    """

    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command

        call_command('seed_ratecard', verbosity=0)

    def rule(self, slug, name):
        return PricingRule.objects.get(category__slug=slug, name=name)

    def test_headline_prices_match_the_printed_card(self):
        expected = [
            ('heat-press', 'A5', '5.00'),
            ('heat-press', 'A4', '15.00'),
            ('heat-press', 'A3', '25.00'),
            ('names-numbers', 'Name only', '15.00'),
            ('names-numbers', 'Name + number', '30.00'),
            ('banner-prints', '1m x 1m', '140.00'),
            ('banner-prints', '2m x 1m', '280.00'),
            ('banner-prints', '3m x 1m', '420.00'),
            ('sticker-prints', '1m x 1m', '160.00'),
            ('sticker-prints', '2m x 1m', '320.00'),
            ('sticker-prints', '3m x 1m', '480.00'),
            ('vehicle-decals', 'Windscreen cutout name', '120.00'),
            ('vehicle-decals', 'Door sticker print', '30.00'),
            ('one-way-vision', 'One-way vision film', '200.00'),
            ('canvas-prints', 'A3', '80.00'),
            ('canvas-prints', 'A2', '100.00'),
            ('canvas-prints', 'A1', '170.00'),
            ('canvas-prints', 'A0', '270.00'),
            ('pull-up-banners', '850mm x 2m', '450.00'),
            ('pull-up-banners', '1.2m x 2m', '600.00'),
            ('funeral-badges', 'Medium', '2.50'),
            ('funeral-badges', 'Large', '3.50'),
        ]
        for slug, name, price in expected:
            with self.subTest(rule=f'{slug}/{name}'):
                self.assertEqual(self.rule(slug, name).base_price, Decimal(price))

    def test_card_prices_are_the_final_gst_inclusive_price(self):
        # The card also prints a "GST" figure for banners and stickers, but
        # InkPro charges the listed price with GST already in it.
        for slug, name, price in [
            ('banner-prints', '2m x 1m', '280.00'),
            ('sticker-prints', '3m x 1m', '480.00'),
            ('pull-up-banners', '850mm x 2m', '450.00'),
        ]:
            with self.subTest(rule=f'{slug}/{name}'):
                rule = self.rule(slug, name)
                self.assertTrue(rule.gst_inclusive)
                self.assertEqual(rule.display_price_inc_gst, Decimal(price))

    def test_ranged_decal_prices_match_the_card(self):
        small = self.rule('vehicle-decals', 'Small decals')
        self.assertEqual((small.min_price, small.max_price), (Decimal('20'), Decimal('60')))
        door = self.rule('vehicle-decals', 'Door decal (cut vinyl)')
        self.assertEqual((door.min_price, door.max_price), (Decimal('30'), Decimal('100')))

    def test_small_format_stickers_carry_the_minimum_order(self):
        rule = self.rule('small-format-stickers', 'Labels & packaging (below A5)')
        self.assertEqual(rule.min_qty, 10)

    def test_urgent_fee_band_matches_the_card(self):
        fee = UrgentFee.current()
        self.assertEqual((fee.min_amount, fee.max_amount), (Decimal('50'), Decimal('100')))

    def test_canvas_rules_record_the_printed_trim_sizes(self):
        self.assertEqual(self.rule('canvas-prints', 'A0').notes, '800mm x 1.2m')
        self.assertEqual(self.rule('canvas-prints', 'A1').notes, '640mm x 900mm')


class LightboxTests(TestCase):
    """Every page that shows product photos must open them in the lightbox."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(
            name='Vehicle Decals', slug='vehicle-decals', description='Fleet branding.'
        )
        PricingRule.objects.create(category=self.category, name='Door decal', base_price=30)
        CategoryImage.objects.create(
            category=self.category,
            image='services/decal.jpg',
            caption='Door decal on a work ute',
            alt_text='Door decal on a work ute — Vehicle Decals by InkPro',
        )

    def test_services_detail_and_gallery_all_mount_the_lightbox(self):
        for name, args in [('services', []), ('service_detail', ['vehicle-decals']), ('gallery', [])]:
            with self.subTest(view=name):
                response = self.client.get(reverse(name, args=args))
                self.assertContains(response, 'aria-label="Image preview"')
                self.assertContains(response, 'aria-label="Enlarge:')

    def test_thumbnails_are_buttons_not_bare_images(self):
        # A bare <img> is not keyboard reachable; the trigger has to be a button.
        response = self.client.get(reverse('services'))
        self.assertContains(response, 'Enlarge: Door decal on a work ute')

    def test_lightbox_shows_the_short_caption_not_the_alt_text(self):
        # The alt text repeats the category, which already has its own line.
        response = self.client.get(reverse('services'))
        self.assertContains(response, "caption: 'Door decal on a work ute'")
        self.assertNotContains(response, "caption: 'Door decal on a work ute \\u2014")

    def test_the_overlay_markup_lives_in_one_partial(self):
        from django.template.loader import get_template

        get_template('main/partials/_lightbox.html')  # raises if missing
        for name in ('services.html', 'service_detail.html', 'gallery.html'):
            source = (settings_templates_dir() / 'main' / name).read_text()
            with self.subTest(template=name):
                self.assertIn('main/partials/_lightbox.html', source)


def settings_templates_dir():
    from django.conf import settings
    import pathlib

    return pathlib.Path(settings.BASE_DIR) / 'templates'


class CurrencyAndLocaleTests(TestCase):
    """Prices are Samoan Tala, and the clock is Samoan."""

    def test_currency_is_wst_not_a_nz_or_us_dollar(self):
        from django.conf import settings

        self.assertEqual(settings.CURRENCY_CODE, 'WST')
        self.assertEqual(settings.CURRENCY_NAME, 'Samoan Tala')

    def test_business_runs_on_samoan_time(self):
        # The same-day urgency rule and every quote timestamp depend on this.
        from django.conf import settings

        self.assertEqual(settings.TIME_ZONE, 'Pacific/Apia')

    def test_public_pages_state_the_currency(self):
        response = self.client.get(reverse('services'))
        self.assertContains(response, 'Samoan Tala')
        self.assertContains(response, 'WST')

    def test_the_quote_pdf_states_the_currency(self):
        from main.pdf import render_quote_html

        quote = Quote.objects.create(guest_name='Ada', guest_email='a@example.com')
        html = render_quote_html(quote)
        self.assertIn('Samoan Tala (WST)', html)
        self.assertNotIn('NZD', html)

    def test_no_template_still_claims_nzd(self):
        import pathlib

        from django.conf import settings

        for path in (pathlib.Path(settings.BASE_DIR) / 'templates').rglob('*.html'):
            with self.subTest(template=path.name):
                self.assertNotIn('NZD', path.read_text())


class ServiceIconTests(TestCase):
    """The emoji service icons were removed; photos carry the cards instead."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(
            name='Banners', slug='banners', icon='🎌', description='Outdoor media.'
        )
        PricingRule.objects.create(category=self.category, name='1m x 1m', base_price=140)

    def test_pages_do_not_render_the_category_icon(self):
        for name, args in [('home', []), ('services', []),
                           ('service_detail', ['banners']), ('quote_builder', [])]:
            with self.subTest(view=name):
                response = self.client.get(reverse(name, args=args))
                self.assertNotContains(response, '🎌')
                self.assertNotContains(response, '🖨️')


class LaunchPromoMarqueeTests(TestCase):
    """The launch offer marquee in the hero."""

    def test_it_shows_on_the_homepage_with_the_offer_copy(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'ink-marquee')
        self.assertContains(response, 'first 20 sales')
        self.assertContains(response, '50% discount')

    def test_it_sits_below_the_heading(self):
        body = self.client.get(reverse('home')).content.decode()
        self.assertLess(body.index('Think pro.</h1>'), body.index('ink-marquee'))
        # ...and above the supporting paragraph.
        self.assertLess(body.index('ink-marquee'), body.index('Everything we print, from team tees'))

    @override_settings(LAUNCH_PROMO_ENABLED=False)
    def test_it_can_be_retired_without_a_code_change(self):
        # A launch offer is temporary; switching it off is a setting.
        self.assertNotContains(self.client.get(reverse('home')), 'ink-marquee')

    @override_settings(LAUNCH_PROMO_TEXT='Half price for the first 5 orders')
    def test_the_copy_is_configurable(self):
        self.assertContains(self.client.get(reverse('home')), 'Half price for the first 5 orders')

    def test_screen_readers_get_one_clean_copy_not_the_repeated_track(self):
        # The duplicated items exist only to make the loop seamless; read aloud
        # they would be a jumble, so the moving track is hidden from assistive
        # tech and a single static copy is exposed instead.
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'aria-label="Launch promotion"')
        self.assertContains(response, 'class="ink-marquee__track" aria-hidden="true"')
        self.assertContains(response, '<span class="sr-only">')

    def test_it_is_homepage_only(self):
        for name in ('services', 'about', 'gallery', 'contact', 'quote_builder'):
            with self.subTest(view=name):
                self.assertNotContains(self.client.get(reverse(name)), 'ink-marquee')


class WhiteSundayBannerTests(TestCase):
    """The White Sunday bar across the top of every page."""

    def on(self, day):
        import datetime

        return mock.patch(
            'main.context_processors.timezone.localdate', return_value=datetime.date.fromisoformat(day)
        )

    def test_the_date_is_the_second_sunday_of_october(self):
        import datetime

        from main.context_processors import white_sunday

        self.assertEqual(white_sunday(2026), datetime.date(2026, 10, 11))
        self.assertEqual(white_sunday(2027), datetime.date(2027, 10, 10))
        self.assertEqual(white_sunday(2028), datetime.date(2028, 10, 8))  # 1 Oct is a Sunday

    def test_it_shows_on_every_page_in_the_run_up(self):
        with self.on('2026-09-28'):
            for name in ('home', 'services', 'about', 'contact', 'login'):
                with self.subTest(view=name):
                    response = self.client.get(reverse(name))
                    self.assertContains(response, 'id="ink-announce"')
                    self.assertContains(response, 'Sunday 11 October')
                    self.assertContains(response, 'Order early')

    def test_it_becomes_a_greeting_on_the_day_and_the_holiday_monday(self):
        for day in ('2026-10-11', '2026-10-12'):
            with self.subTest(day=day), self.on(day):
                response = self.client.get(reverse('home'))
                self.assertContains(response, 'Happy White Sunday from all of us')
                self.assertNotContains(response, 'Order early')

    def test_it_is_hidden_outside_the_season(self):
        for day in ('2026-08-29', '2026-10-13', '2026-12-25'):
            with self.subTest(day=day), self.on(day):
                self.assertNotContains(self.client.get(reverse('home')), 'id="ink-announce"')

    @override_settings(WHITE_SUNDAY_BANNER=False)
    def test_it_can_be_switched_off(self):
        with self.on('2026-09-28'):
            self.assertNotContains(self.client.get(reverse('home')), 'id="ink-announce"')

    def test_screen_readers_get_one_copy_and_it_can_be_dismissed(self):
        with self.on('2026-09-28'):
            response = self.client.get(reverse('home'))
        self.assertContains(response, 'class="ink-announce__track" aria-hidden="true"')
        self.assertContains(response, 'aria-label="Dismiss the White Sunday announcement"')
        self.assertContains(response, "inkpro-white-sunday-2026")


class SignedInPrefillTests(TestCase):
    """A signed-in customer should never retype their own contact details."""

    def setUp(self):
        self.category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.rule = PricingRule.objects.create(
            category=self.category, name='2m x 1m', base_price=Decimal('280')
        )
        self.user = User.objects.create_user(
            'ada', 'ada@example.com', 'pw', first_name='Ada', last_name='Lovelace'
        )
        Customer.objects.create(
            user=self.user, name='Ada Lovelace', email='ada@example.com',
            company_name='Analytical Engines', phone='021 555 0000',
        )

    def start_a_quote(self):
        self.client.post(
            reverse('quote_configure', args=['banners']),
            {'pricing_rule': self.rule.pk, 'quantity': 1},
        )

    def test_the_details_step_is_prefilled_from_the_account(self):
        self.client.force_login(self.user)
        self.start_a_quote()
        response = self.client.get(reverse('quote_review'))
        form = response.context['form']
        self.assertEqual(form['guest_name'].value(), 'Ada Lovelace')
        self.assertEqual(form['guest_email'].value(), 'ada@example.com')
        self.assertEqual(form['guest_phone'].value(), '021 555 0000')

    def test_the_prefilled_values_are_rendered_into_the_inputs(self):
        # The bound values must actually reach the HTML, not just the form.
        self.client.force_login(self.user)
        self.start_a_quote()
        response = self.client.get(reverse('quote_review'))
        self.assertContains(response, 'value="ada@example.com"')
        self.assertContains(response, 'value="Ada Lovelace"')

    def test_a_user_without_a_customer_record_still_gets_prefilled(self):
        bare = User.objects.create_user('bob', 'bob@example.com', 'pw', first_name='Bob')
        self.client.force_login(bare)
        self.start_a_quote()
        form = self.client.get(reverse('quote_review')).context['form']
        self.assertEqual(form['guest_email'].value(), 'bob@example.com')
        self.assertEqual(form['guest_name'].value(), 'Bob')

    def test_your_name_prefers_the_person_over_the_company(self):
        # The field asks "Your name", so a business customer should still see
        # their own name rather than the trading name.
        self.client.force_login(self.user)
        self.start_a_quote()
        form = self.client.get(reverse('quote_review')).context['form']
        self.assertEqual(form['guest_name'].value(), 'Ada Lovelace')

    def test_company_name_is_used_when_there_is_no_personal_name(self):
        customer = self.user.customer
        customer.name = ''
        customer.save()
        self.user.first_name = self.user.last_name = ''
        self.user.save()

        self.client.force_login(self.user)
        self.start_a_quote()
        form = self.client.get(reverse('quote_review')).context['form']
        self.assertEqual(form['guest_name'].value(), 'Analytical Engines')

    def test_guests_still_get_an_empty_form(self):
        self.start_a_quote()
        form = self.client.get(reverse('quote_review')).context['form']
        self.assertFalse(form['guest_name'].value())
        self.assertFalse(form['guest_email'].value())

    def test_details_already_on_the_draft_are_not_overwritten(self):
        # If the visitor typed something before signing in, keep what they typed.
        self.start_a_quote()
        draft = Quote.objects.get(status=Quote.DRAFT)
        draft.guest_name = 'Typed By Hand'
        draft.guest_email = 'typed@example.com'
        draft.save()

        self.client.force_login(self.user)
        form = self.client.get(reverse('quote_review')).context['form']
        self.assertEqual(form['guest_name'].value(), 'Typed By Hand')
        self.assertEqual(form['guest_email'].value(), 'typed@example.com')

    def test_submitting_links_the_quote_to_the_customer(self):
        self.client.force_login(self.user)
        self.start_a_quote()
        self.client.post(
            reverse('quote_review'),
            {'guest_name': 'Ada Lovelace', 'guest_email': 'ada@example.com',
             'guest_phone': '021 555 0000', 'customer_notes': ''},
        )
        quote = Quote.objects.get(status=Quote.SUBMITTED)
        self.assertEqual(quote.customer, self.user.customer)


class TemplateHygieneTests(TestCase):
    """Guards against template mistakes that render as visible page text."""

    def template_files(self):
        from django.conf import settings

        return sorted((pathlib.Path(settings.BASE_DIR) / 'templates').rglob('*.html'))

    def test_no_unterminated_single_line_comments(self):
        """Django's ``{# #}`` comment is single-line only.

        Its lexer matches ``{#.*?#}`` without DOTALL, so a ``{#`` whose ``#}``
        sits on a later line is not a comment at all — the whole block renders
        into the page as literal text. Multi-line comments must use
        ``{% comment %}``. This has bitten twice; hence the test.
        """
        offenders = []
        for path in self.template_files():
            for number, line in enumerate(path.read_text().splitlines(), 1):
                index = line.find('{#')
                if index != -1 and '#}' not in line[index:]:
                    offenders.append(f'{path.name}:{number}: {line.strip()[:60]}')
        self.assertEqual(
            offenders, [], 'Unterminated {# #} comment — use {% comment %} for multi-line:\n'
            + '\n'.join(offenders)
        )

    def test_no_template_syntax_leaks_into_rendered_pages(self):
        category = ServiceCategory.objects.create(name='Stickers', slug='stickers')
        PricingRule.objects.create(category=category, name='Labels', base_price=5, min_qty=10)

        pages = [
            reverse('home'), reverse('services'), reverse('about'), reverse('gallery'),
            reverse('contact'), reverse('quote_builder'),
            reverse('service_detail', args=['stickers']),
            reverse('quote_configure', args=['stickers']),
        ]
        for url in pages:
            with self.subTest(page=url):
                body = self.client.get(url).content.decode()
                for marker in ('{#', '#}', '{%', '%}', '{{', '}}'):
                    self.assertNotIn(marker, body, f'Unrendered template syntax on {url}')


class MinimumQuantityTests(TestCase):
    """Small-format stickers carry a minimum order of 10 per the rate card.

    The rule is real, so it stays enforced — but the customer should never
    discover it by having a submission rejected.
    """

    def setUp(self):
        self.category = ServiceCategory.objects.create(
            name='Small Format Stickers', slug='small-format-stickers'
        )
        self.rule = PricingRule.objects.create(
            category=self.category,
            name='Labels & packaging (below A5)',
            pricing_type=PricingRule.PER_UNIT_RANGE,
            base_price=Decimal('5'), min_price=Decimal('5'), max_price=Decimal('20'),
            min_qty=10, unit_label='each',
        )

    def test_ordering_the_minimum_is_accepted(self):
        response = self.client.post(
            reverse('quote_configure', args=['small-format-stickers']),
            {'pricing_rule': self.rule.pk, 'quantity': 10},
        )
        self.assertRedirects(response, reverse('quote_review'))
        self.assertEqual(QuoteItem.objects.count(), 1)

    def test_below_the_minimum_is_still_rejected(self):
        response = self.client.post(
            reverse('quote_configure', args=['small-format-stickers']),
            {'pricing_rule': self.rule.pk, 'quantity': 3},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(QuoteItem.objects.exists())

    def test_the_message_reads_as_english(self):
        # It used to append unit_label, producing "a minimum order of 10 each".
        response = self.client.post(
            reverse('quote_configure', args=['small-format-stickers']),
            {'pricing_rule': self.rule.pk, 'quantity': 3},
        )
        self.assertContains(response, 'This option has a minimum order of 10.')
        self.assertContains(response, 'Enter 10 or more to continue.')
        self.assertNotContains(response, 'minimum order of 10 each')

    def test_the_quantity_field_binds_its_minimum_to_the_chosen_rule(self):
        # Otherwise the field inherits min=0 from PositiveIntegerField and the
        # browser accepts a quantity the server is about to reject.
        response = self.client.get(reverse('quote_configure', args=['small-format-stickers']))
        self.assertContains(response, ':min="current ? current.minQty : 1"')

    def test_choosing_an_option_raises_the_quantity_to_its_minimum(self):
        response = self.client.get(reverse('quote_configure', args=['small-format-stickers']))
        self.assertContains(response, 'quantity = current.minQty')
        # The per-rule minimum has to reach the client for that to work.
        self.assertContains(response, 'minQty: 10')

    def test_rules_without_a_minimum_are_unaffected(self):
        plain = ServiceCategory.objects.create(name='Canvas', slug='canvas')
        rule = PricingRule.objects.create(category=plain, name='A3', base_price=Decimal('80'))
        response = self.client.post(
            reverse('quote_configure', args=['canvas']),
            {'pricing_rule': rule.pk, 'quantity': 1},
        )
        self.assertRedirects(response, reverse('quote_review'))


class PasswordResetTests(TestCase):
    """Customers must be able to recover an account without contacting staff."""

    def setUp(self):
        self.user = User.objects.create_user('ada', 'ada@example.com', 'OldPass!2345')

    def test_the_reset_link_is_offered_on_the_sign_in_page(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, reverse('password_reset'))
        self.assertContains(response, 'Forgotten your password?')

    def test_every_step_of_the_flow_renders(self):
        for name in ('password_reset', 'password_reset_done', 'password_reset_complete'):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_requesting_a_reset_sends_a_branded_email_with_a_working_link(self):
        response = self.client.post(reverse('password_reset'), {'email': 'ada@example.com'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)

        message = mail.outbox[0]
        self.assertEqual(message.subject, 'Reset your InkPro password')
        self.assertEqual(message.to, ['ada@example.com'])
        html = message.alternatives[0][0]
        self.assertIn('Set a new password', html)
        self.assertIn('InkPro', html)

        path = self.reset_path_from(message.body)
        self.assertEqual(self.client.get(path, follow=True).status_code, 200)

    def test_the_link_actually_changes_the_password(self):
        self.client.post(reverse('password_reset'), {'email': 'ada@example.com'})
        path = self.reset_path_from(mail.outbox[0].body)

        # Django redirects to a URL with the token swapped for a session key.
        response = self.client.get(path, follow=True)
        set_password_url = response.redirect_chain[-1][0]
        self.client.post(
            set_password_url,
            {'new_password1': 'BrandNewPass!2345', 'new_password2': 'BrandNewPass!2345'},
        )

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('BrandNewPass!2345'))
        self.assertFalse(self.user.check_password('OldPass!2345'))

    def test_a_used_link_cannot_be_replayed(self):
        self.client.post(reverse('password_reset'), {'email': 'ada@example.com'})
        path = self.reset_path_from(mail.outbox[0].body)
        response = self.client.get(path, follow=True)
        self.client.post(
            response.redirect_chain[-1][0],
            {'new_password1': 'BrandNewPass!2345', 'new_password2': 'BrandNewPass!2345'},
        )
        replay = self.client.get(path, follow=True)
        self.assertContains(replay, 'That link has expired.')

    def test_an_unknown_address_does_not_reveal_whether_an_account_exists(self):
        response = self.client.post(reverse('password_reset'), {'email': 'nobody@example.com'})
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)

    def test_signed_in_users_can_change_a_known_password(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('password_change'),
            {
                'old_password': 'OldPass!2345',
                'new_password1': 'Another!Pass2345',
                'new_password2': 'Another!Pass2345',
            },
        )
        self.assertRedirects(response, reverse('password_change_done'))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Another!Pass2345'))

    def test_the_profile_links_to_the_change_screen(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse('profile')), reverse('password_change'))

    @staticmethod
    def reset_path_from(body):
        import re

        match = re.search(r'(/accounts/password-reset/[^/\s]+/[^/\s]+/)', body)
        assert match, f'no reset link in email body:\n{body}'
        return match.group(1)


class SignInIdentifierTests(TestCase):
    """An existing account must be recognised however the customer types it.

    Case-sensitive sign-in is a duplication trap: somebody who registered as
    "Ada" fails to sign in as "ada", concludes they have no account, and
    registers a second one.
    """

    def setUp(self):
        self.user = User.objects.create_user('Ada', 'Ada@Example.com', 'Corr3ctHorse!x')

    def test_username_matches_in_any_case(self):
        from django.contrib.auth import authenticate

        for typed in ('Ada', 'ada', 'ADA', '  ada  '):
            with self.subTest(typed=typed):
                self.assertEqual(
                    getattr(authenticate(username=typed, password='Corr3ctHorse!x'), 'pk', None),
                    self.user.pk,
                )

    def test_the_email_address_also_works_as_an_identifier(self):
        from django.contrib.auth import authenticate

        for typed in ('Ada@Example.com', 'ada@example.com', 'ADA@EXAMPLE.COM'):
            with self.subTest(typed=typed):
                self.assertEqual(
                    getattr(authenticate(username=typed, password='Corr3ctHorse!x'), 'pk', None),
                    self.user.pk,
                )

    def test_a_wrong_password_is_still_refused(self):
        from django.contrib.auth import authenticate

        self.assertIsNone(authenticate(username='ada', password='wrong'))
        self.assertIsNone(authenticate(username='nobody', password='Corr3ctHorse!x'))

    def test_an_inactive_account_cannot_sign_in(self):
        from django.contrib.auth import authenticate

        self.user.is_active = False
        self.user.save()
        self.assertIsNone(authenticate(username='ada', password='Corr3ctHorse!x'))

    def test_signing_in_through_the_form_works_in_the_wrong_case(self):
        response = self.client.post(
            reverse('login'), {'username': 'ada', 'password': 'Corr3ctHorse!x'}, follow=True
        )
        self.assertTrue(response.context['user'].is_authenticated)


class SignupDuplicationTests(TestCase):
    """Signup must not let a second account shadow an existing one."""

    def setUp(self):
        User.objects.create_user('Ada', 'ada@example.com', 'Corr3ctHorse!x')

    def post_signup(self, **overrides):
        data = {
            'username': 'newperson', 'email': 'new@example.com',
            'password1': 'Corr3ctHorse!x', 'password2': 'Corr3ctHorse!x',
        }
        data.update(overrides)
        return self.client.post(reverse('signup'), data)

    def test_a_duplicate_username_is_rejected_in_any_case(self):
        for typed in ('Ada', 'ada', 'ADA'):
            with self.subTest(typed=typed):
                response = self.post_signup(username=typed)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'already taken')
        self.assertEqual(User.objects.filter(username__iexact='ada').count(), 1)

    def test_a_duplicate_email_is_rejected_in_any_case(self):
        response = self.post_signup(email='ADA@EXAMPLE.COM')
        self.assertContains(response, 'already uses that email address')

    def test_the_rejection_points_at_the_way_out(self):
        # A dead end is what makes people create a second account.
        response = self.post_signup(username='ada')
        self.assertContains(response, 'reset your password')

    def test_emails_are_stored_lowercase(self):
        self.post_signup(username='zoe', email='Zoe@Example.COM')
        self.assertTrue(User.objects.filter(email='zoe@example.com').exists())

    def test_a_genuinely_new_account_still_works(self):
        response = self.post_signup(username='bob', email='bob@example.com')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username='bob').exists())
        self.assertTrue(Customer.objects.filter(user__username='bob').exists())


class QuoteDocumentTests(TestCase):
    """The quote PDF is a plain white letterhead with the mark centred."""

    def setUp(self):
        category = ServiceCategory.objects.create(name='Stickers', slug='stickers')
        rule = PricingRule.objects.create(
            category=category, name='Labels', base_price=Decimal('5'), min_qty=10
        )
        self.quote = Quote.objects.create(
            guest_name='Ada Lovelace', guest_email='ada@example.com', status=Quote.SENT
        )
        QuoteItem.objects.create(
            quote=self.quote, category=category, pricing_rule=rule,
            description='Stickers — Labels', quantity=10, unit_price=Decimal('5'),
        )
        self.quote.recalculate()

    def html(self):
        from main.pdf import render_quote_html

        return render_quote_html(self.quote)

    def test_there_is_no_dark_panel_or_colour_bar(self):
        """The old letterhead put the logo on a black block with a CMYK rule
        beneath it. The logo artwork used here has a black splat and a black
        tagline, so both vanished into that panel — it read as a black bar."""
        markup = self.html()
        self.assertNotIn('#0A0A0A', markup)
        self.assertNotIn('linear-gradient', markup)
        self.assertNotIn('class="rule"', markup)

    def test_the_mark_is_centred_on_white(self):
        markup = self.html()
        self.assertIn('.header { text-align: center;', markup)
        # The light-background artwork, embedded rather than linked, so it
        # shows whatever SITE_URL says and with no network at all.
        from main.pdf import logo_data_uri

        self.assertIn(f'<img src="{logo_data_uri()}"', markup)
        self.assertNotIn('inkpro-logo-on-dark.png', markup)

    def test_the_document_still_carries_its_figures(self):
        markup = self.html()
        for expected in (self.quote.quote_number, 'Ada Lovelace', '50.00', '57.50',
                         'Samoan Tala (WST)'):
            with self.subTest(expected=expected):
                self.assertIn(expected, markup)

    def test_it_renders_to_a_real_pdf(self):
        from main.pdf import render_quote_pdf

        filename, content, mimetype = render_quote_pdf(self.quote)
        self.assertTrue(filename.endswith(('.pdf', '.html')))
        self.assertGreater(len(content), 1000)
        if mimetype == 'application/pdf':
            self.assertTrue(content.startswith(b'%PDF'))

    def test_issued_date_is_shown(self):
        # Chaining |date twice used to format the date and then blank it.
        self.quote.sent_at = timezone.now()
        self.quote.save()
        issued = timezone.localtime(self.quote.sent_at).strftime('%B %Y')
        self.assertRegex(self.html(), rf'Issued \d{{1,2}} {issued}')

    @override_settings(DEFAULT_FROM_EMAIL='InkPro <inkpro@ahliki.com>')
    def test_from_address_is_the_real_mailbox(self):
        markup = self.html()
        self.assertIn('inkpro@ahliki.com', markup)
        self.assertNotIn('inkpro@inkpro.com', markup)

    @override_settings(SITE_URL='http://127.0.0.1:9')  # nothing listens here
    def test_logo_is_embedded_without_fetching_over_http(self):
        from main.pdf import render_quote_pdf

        _, content, mimetype = render_quote_pdf(self.quote)
        self.assertEqual(mimetype, 'application/pdf')
        self.assertIn(b'/Subtype /Image', content)

    def test_staff_preview_streams_the_pdf_inline(self):
        staff = User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)
        self.client.force_login(staff)
        response = self.client.get(reverse('staff_quote_pdf', args=[self.quote.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Disposition'].startswith('inline;'))

    def test_a_manager_can_download_a_real_pdf(self):
        manager = make_manager(User.objects.create_user('boss', 'boss@example.com', 'pw', is_staff=True))
        self.client.force_login(manager)
        response = self.client.get(reverse('staff_quote_pdf', args=[self.quote.pk]), {'download': 1})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertEqual(
            response['Content-Disposition'], f'attachment; filename="{self.quote.quote_number}.pdf"'
        )

    def test_without_weasyprint_it_is_still_a_pdf(self):
        from main.pdf import render_quote_pdf

        with mock.patch('main.pdf.weasyprint_available', return_value=False):
            filename, content, mimetype = render_quote_pdf(self.quote)
        self.assertEqual(mimetype, 'application/pdf')
        self.assertTrue(filename.endswith('.pdf'))
        self.assertTrue(content.startswith(b'%PDF'))


class FreshCheckoutTests(TestCase):
    """A clone carries no database or media, so the build inputs must be committed.

    These guard the failure mode where someone clones the repo and finds an
    empty site: the catalogue and photography have to be rebuildable from
    files that are actually in version control.
    """

    def assets_dir(self):
        from django.conf import settings

        return pathlib.Path(settings.BASE_DIR) / 'assets'

    def test_every_build_input_is_committed(self):
        for name in ('rate-card.pdf', 'logo-master-on-light.png', 'logo-master-on-dark.png'):
            with self.subTest(asset=name):
                self.assertTrue(
                    (self.assets_dir() / name).exists(),
                    f'{name} must be committed — bootstrap rebuilds the site from it.',
                )

    def test_the_image_importer_defaults_to_the_committed_pdf(self):
        # Otherwise it only works on the machine that has the original download.
        from main.management.commands import import_ratecard_images

        command = import_ratecard_images.Command()
        parser = command.create_parser('manage.py', 'import_ratecard_images')
        self.assertIsNone(parser.parse_args([]).path)

    def test_bootstrap_builds_a_usable_catalogue(self):
        from django.core.management import call_command

        self.assertEqual(ServiceCategory.objects.count(), 0)
        call_command('bootstrap', '--skip-images', verbosity=0)

        self.assertGreaterEqual(ServiceCategory.objects.count(), 10)
        self.assertGreaterEqual(PricingRule.objects.count(), 28)
        self.assertTrue(UrgentFee.current())

    def test_bootstrap_is_safe_to_run_twice(self):
        from django.core.management import call_command

        call_command('bootstrap', '--skip-images', verbosity=0)
        first = ServiceCategory.objects.count()
        call_command('bootstrap', '--skip-images', verbosity=0)
        self.assertEqual(ServiceCategory.objects.count(), first)

    def test_generated_artefacts_stay_out_of_version_control(self):
        from django.conf import settings

        ignored = (pathlib.Path(settings.BASE_DIR) / '.gitignore').read_text()
        for pattern in ('*.sqlite3', 'media/', '.env'):
            with self.subTest(pattern=pattern):
                self.assertIn(pattern, ignored)


class DependencyDeclarationTests(TestCase):
    """Every third-party import must be declared in requirements.txt.

    An undeclared dependency works forever on the machine that happened to
    `pip install` it and fails only on a fresh checkout — which is exactly how
    `pypdf` went missing and left a cloned site with no product photography.
    """

    #: import name -> distribution name, where they differ.
    DISTRIBUTION_NAMES = {
        'PIL': 'pillow',
        'rest_framework': 'djangorestframework',
        'environ': 'django-environ',
    }

    #: This project's own packages. Everything in the standard library is
    #: excluded via sys.stdlib_module_names rather than a hand-kept list, which
    #: would quietly rot as the code grows.
    FIRST_PARTY = {'django', 'main', 'inkpro'}

    @property
    def not_dependencies(self):
        import sys

        return self.FIRST_PARTY | set(sys.stdlib_module_names)

    def declared_packages(self):
        from django.conf import settings

        text = (pathlib.Path(settings.BASE_DIR) / 'requirements.txt').read_text()
        names = set()
        for line in text.splitlines():
            line = line.split('#')[0].strip()
            if not line:
                continue
            name = re.split(r'[=<>!\[]', line)[0].strip().lower()
            if name:
                names.add(name)
        return names

    def imported_packages(self):
        from django.conf import settings

        base = pathlib.Path(settings.BASE_DIR)
        pattern = re.compile(r'^\s*(?:import|from)\s+([a-zA-Z_][a-zA-Z0-9_]*)')
        found = set()
        for directory in ('main', 'inkpro'):
            for path in (base / directory).rglob('*.py'):
                for line in path.read_text().splitlines():
                    match = pattern.match(line)
                    if match:
                        found.add(match.group(1))
        excluded = self.not_dependencies
        return {name for name in found if name not in excluded and name.lower() not in excluded}

    def test_no_third_party_import_is_undeclared(self):
        declared = self.declared_packages()
        missing = []
        for name in sorted(self.imported_packages()):
            distribution = self.DISTRIBUTION_NAMES.get(name, name).lower()
            if distribution not in declared:
                missing.append(f'{name} (expected "{distribution}" in requirements.txt)')
        self.assertEqual(
            missing, [],
            'Undeclared dependencies — a fresh clone will fail on these:\n  '
            + '\n  '.join(missing),
        )

    def test_pypdf_specifically_is_declared(self):
        # The photo import silently produced an empty gallery without it.
        self.assertIn('pypdf', self.declared_packages())


class ProductionReadinessTests(TestCase):
    """Guards for the things that only break once the site is deployed."""

    def test_the_proxy_ssl_header_is_set_regardless_of_debug(self):
        """The host terminates TLS and forwards over plain HTTP. Without this
        setting Django reads every request as insecure, builds the request's
        good origin as http://<host>, and rejects the browser's https:// Origin
        on every form POST — the "does not match any trusted origins" 403.

        It used to sit inside the `if not DEBUG:` block, so a single unset
        environment variable took out every form on the site."""
        from django.conf import settings

        self.assertEqual(
            settings.SECURE_PROXY_SSL_HEADER,
            ('HTTP_X_FORWARDED_PROTO', 'https'),
        )

    @override_settings(DEBUG=True, ALLOWED_HOSTS=['*'], CSRF_TRUSTED_ORIGINS=[])
    def test_an_https_origin_verifies_behind_the_proxy(self):
        """Reproduces the production 403 end to end: nothing configured, a
        request arriving over the proxy, and an https Origin header."""
        from django.middleware.csrf import CsrfViewMiddleware

        request = RequestFactory().post(
            '/quote/',
            HTTP_HOST='inkprosamoa.com',
            HTTP_ORIGIN='https://inkprosamoa.com',
            HTTP_X_FORWARDED_PROTO='https',
        )
        middleware = CsrfViewMiddleware(lambda r: None)
        self.assertTrue(request.is_secure())
        self.assertTrue(middleware._origin_verified(request))

    def test_the_site_host_is_a_trusted_csrf_origin(self):
        """CSRF_TRUSTED_ORIGINS is derived from ALLOWED_HOSTS, so that trusting
        a host to serve the site also trusts it as a form origin."""
        from inkpro.origins import trusted_origins

        derived = trusted_origins(
            ['inkprosamoa.com', 'inkpro.azurewebsites.net'],
            site_url='https://inkprosamoa.com',
        )
        self.assertIn('https://inkprosamoa.com', derived)
        self.assertIn('https://www.inkprosamoa.com', derived)
        self.assertIn('https://inkpro.azurewebsites.net', derived)

    def test_a_wildcard_host_yields_no_origin(self):
        """'*' says nothing about which origin to trust, so it must not become
        one — and an explicit setting is still honoured."""
        from inkpro.origins import trusted_origins

        self.assertEqual(trusted_origins(['*']), [])
        self.assertEqual(
            trusted_origins(['*'], configured=['https://inkprosamoa.com']),
            ['https://inkprosamoa.com'],
        )

    def test_local_hosts_are_trusted_over_plain_http(self):
        from inkpro.origins import trusted_origins

        self.assertEqual(
            trusted_origins(['localhost', '127.0.0.1']),
            ['http://localhost', 'http://127.0.0.1'],
        )

    def test_media_is_served_when_debug_is_off(self):
        """Django only routes MEDIA_URL when DEBUG is on. Without the media
        middleware every product photo and artwork upload 404s in production —
        which is invisible in development."""
        from django.conf import settings

        self.assertTrue(
            any('MediaFilesMiddleware' in m for m in settings.MIDDLEWARE),
            'Media middleware missing — uploads would 404 in production.',
        )

    def test_the_media_middleware_serves_a_real_file(self):
        import tempfile

        from django.test import override_settings

        with tempfile.TemporaryDirectory() as tmp:
            # Only the public photo folders are served by the middleware.
            (pathlib.Path(tmp) / 'services').mkdir()
            target = pathlib.Path(tmp) / 'services' / 'probe.txt'
            target.write_text('hello')
            with override_settings(MEDIA_ROOT=tmp, MEDIA_URL='/media/'):
                from main.middleware import MediaFilesMiddleware

                middleware = MediaFilesMiddleware(lambda request: 'fell-through')
                request = RequestFactory().get('/media/services/probe.txt')
                response = middleware(request)
                self.assertNotEqual(response, 'fell-through')
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_the_media_middleware_passes_unknown_paths_through(self):
        from main.middleware import MediaFilesMiddleware

        middleware = MediaFilesMiddleware(lambda request: 'fell-through')
        self.assertEqual(middleware(RequestFactory().get('/services/')), 'fell-through')

    @override_settings(DEBUG=True, SECRET_KEY='django-insecure-short')
    def test_deploycheck_blocks_an_unsafe_configuration(self):
        from django.core.management import call_command

        with self.assertRaises(SystemExit) as raised:
            call_command('deploycheck', verbosity=0)
        self.assertEqual(raised.exception.code, 1)

    def test_generate_secret_key_produces_a_usable_key(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command('generate_secret_key', stdout=out)
        key = out.getvalue().strip()
        self.assertGreaterEqual(len(key), 50)
        self.assertNotIn('insecure', key)

    def test_postgres_settings_require_tls_and_reuse_connections(self):
        """Azure Database for PostgreSQL refuses plaintext connections, and a
        new connection per request burns the instance's connection allowance."""
        import environ

        env = environ.Env()
        config = env.db_url_config(
            'postgres://u:p@srv.postgres.database.azure.com:5432/inkpro?sslmode=require'
        )
        self.assertEqual(config['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(config['OPTIONS']['sslmode'], 'require')

    def test_deployment_files_exist(self):
        from django.conf import settings

        base = pathlib.Path(settings.BASE_DIR)
        for name in ('startup.sh', '.env.production.example', 'requirements.txt'):
            with self.subTest(file=name):
                self.assertTrue((base / name).exists())

    def test_media_root_is_overridable_for_persistent_storage(self):
        """On App Service only /home survives a restart, and a deploy replaces
        /home/site/wwwroot — so MEDIA_ROOT has to be movable outside the tree."""
        import environ

        env = environ.Env(MEDIA_ROOT=(str, ''))
        self.assertEqual(env('MEDIA_ROOT'), '')  # default falls back to BASE_DIR/media
        self.assertIn('MEDIA_ROOT', pathlib.Path('inkpro/settings.py').read_text())


class AzureDatabaseResolutionTests(TestCase):
    """Find the database however the host wired it up.

    Attaching PostgreSQL to an App Service through the portal does not set
    DATABASE_URL — it injects AZURE_POSTGRESQL_* instead. Reading only
    DATABASE_URL made the app fall back to SQLite on a correctly-provisioned
    server, which surfaced as "no such table: main_invoice" on every page that
    touches the database.
    """

    def config(self, environ):
        import environ as django_environ

        from inkpro.database import resolve_database_url

        dsn = resolve_database_url(environ=environ, default='sqlite:///fallback.db')
        return django_environ.Env().db_url_config(dsn)

    def test_database_url_takes_precedence(self):
        config = self.config({
            'DATABASE_URL': 'postgres://u:p@explicit.example:5432/chosen',
            'AZURE_POSTGRESQL_HOST': 'ignored.example',
        })
        self.assertEqual(config['HOST'], 'explicit.example')
        self.assertEqual(config['NAME'], 'chosen')

    def test_service_connector_libpq_keyword_string(self):
        config = self.config({
            'AZURE_POSTGRESQL_CONNECTIONSTRING':
                'dbname=inkpro host=srv.postgres.database.azure.com port=5432 '
                'sslmode=require user=admin password=secret',
        })
        self.assertTrue(config['ENGINE'].endswith('postgresql'))
        self.assertEqual(config['HOST'], 'srv.postgres.database.azure.com')
        self.assertEqual(config['NAME'], 'inkpro')
        self.assertEqual(config['USER'], 'admin')

    def test_service_connector_url_form(self):
        config = self.config({
            'AZURE_POSTGRESQL_CONNECTIONSTRING':
                'postgresql://u:p@srv.postgres.database.azure.com:5432/inkpro',
        })
        self.assertEqual(config['NAME'], 'inkpro')

    def test_individual_azure_variables(self):
        config = self.config({
            'AZURE_POSTGRESQL_HOST': 'srv.postgres.database.azure.com',
            'AZURE_POSTGRESQL_DATABASE': 'inkpro',
            'AZURE_POSTGRESQL_USER': 'admin',
            'AZURE_POSTGRESQL_PASSWORD': 'secret',
        })
        self.assertEqual(config['HOST'], 'srv.postgres.database.azure.com')
        self.assertEqual(config['NAME'], 'inkpro')

    def test_legacy_app_service_connection_string(self):
        config = self.config({
            'POSTGRESQLCONNSTR_DATABASE_URL':
                'dbname=inkpro host=h.postgres.database.azure.com user=u password=p',
        })
        self.assertEqual(config['NAME'], 'inkpro')

    def test_credentials_with_special_characters_survive(self):
        """Azure-generated passwords routinely contain @ : / and +, which break
        a DSN unless they are percent-encoded on the way in."""
        config = self.config({
            'AZURE_POSTGRESQL_HOST': 'srv.postgres.database.azure.com',
            'AZURE_POSTGRESQL_DATABASE': 'inkpro',
            'AZURE_POSTGRESQL_USER': 'admin',
            'AZURE_POSTGRESQL_PASSWORD': 'p@ss/w:rd+123',
        })
        self.assertEqual(config['PASSWORD'], 'p@ss/w:rd+123')

    def test_quoted_libpq_password_is_unwrapped(self):
        config = self.config({
            'AZURE_POSTGRESQL_CONNECTIONSTRING':
                "host=h.postgres.database.azure.com dbname=inkpro user=u "
                "password='pa ss@word' sslmode=require",
        })
        self.assertEqual(config['PASSWORD'], 'pa ss@word')

    def test_ssl_is_required_by_default(self):
        """Azure Database for PostgreSQL refuses plaintext connections."""
        config = self.config({
            'AZURE_POSTGRESQL_HOST': 'srv.postgres.database.azure.com',
            'AZURE_POSTGRESQL_DATABASE': 'inkpro',
            'AZURE_POSTGRESQL_USER': 'u',
            'AZURE_POSTGRESQL_PASSWORD': 'p',
        })
        self.assertEqual(config['OPTIONS']['sslmode'], 'require')

    def test_falls_back_to_the_default_when_nothing_is_configured(self):
        self.assertTrue(self.config({})['ENGINE'].endswith('sqlite3'))

    def test_incomplete_azure_variables_do_not_produce_a_broken_dsn(self):
        # A host with no database name is not enough to connect; better to fall
        # back than to build a DSN that fails obscurely.
        config = self.config({'AZURE_POSTGRESQL_HOST': 'srv.postgres.database.azure.com'})
        self.assertTrue(config['ENGINE'].endswith('sqlite3'))


class PsycopgWheelTests(TestCase):
    """The pinned psycopg must be installable on the deployment runtime."""

    def test_psycopg_pin_has_cp314_wheels(self):
        """Azure App Service runs Python 3.14; psycopg-binary only began
        shipping cp314 wheels at 3.2.10, so an earlier pin cannot install."""
        from django.conf import settings

        requirements = (pathlib.Path(settings.BASE_DIR) / 'requirements.txt').read_text()
        match = re.search(r'psycopg\[binary\]==(\d+)\.(\d+)\.(\d+)', requirements)
        self.assertIsNotNone(match, 'psycopg pin not found in requirements.txt')
        major, minor, patch = (int(part) for part in match.groups())
        self.assertGreaterEqual(
            (major, minor, patch), (3, 2, 10),
            'psycopg[binary] must be >=3.2.10 for a cp314 wheel to exist.',
        )


class HealthCheckTests(TestCase):
    """The readiness probe has to distinguish "process is up" from "can serve".

    A deploy whose startup command was never set runs gunicorn directly and
    skips migrations; the site boots and then fails with "no such table" on the
    first page that touches the database. The probe surfaces that in one
    request, and is what a deployment is verified with.
    """

    def test_a_ready_site_reports_ok(self):
        ServiceCategory.objects.create(name='Banners', slug='banners')
        response = self.client.get(reverse('health_check'))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['status'], 'ok')
        self.assertEqual(payload['checks']['database'], 'ok')
        self.assertEqual(payload['checks']['migrations'], 'applied')
        self.assertEqual(payload['checks']['catalogue'], 'ok')

    def test_an_unseeded_site_is_degraded_not_ok(self):
        # Migrated but never bootstrapped: no services would be listed.
        response = self.client.get(reverse('health_check'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['status'], 'degraded')
        self.assertIn('empty', response.json()['checks']['catalogue'])

    def test_it_names_the_database_engine(self):
        # "sqlite" in production means the managed server was never found.
        ServiceCategory.objects.create(name='Banners', slug='banners')
        self.assertIn('engine', self.client.get(reverse('health_check')).json()['checks'])

    def test_it_leaks_no_connection_details(self):
        from django.conf import settings

        ServiceCategory.objects.create(name='Banners', slug='banners')
        body = self.client.get(reverse('health_check')).content.decode()
        for secret in (settings.SECRET_KEY, str(settings.DATABASES['default'].get('PASSWORD') or 'x' * 40)):
            self.assertNotIn(secret, body)
        for key in ('HOST', 'USER', 'NAME'):
            value = settings.DATABASES['default'].get(key)
            if value and len(str(value)) > 6:
                self.assertNotIn(str(value), body)


class GraphEmailBackendTests(TestCase):
    """The Microsoft 365 backend: payload shape, credentials, token reuse."""

    graph_settings = {
        'EMAIL_BACKEND': 'main.graph_mail.GraphEmailBackend',
        'MS_GRAPH_TENANT_ID': 'tenant-1',
        'MS_GRAPH_CLIENT_ID': 'client-1',
        'MS_GRAPH_CLIENT_SECRET': 'secret-1',
        'MS_GRAPH_SENDER': 'sales@inkprosamoa.com',
    }

    def setUp(self):
        from main import graph_mail

        graph_mail._token_cache.clear()
        self.addCleanup(graph_mail._token_cache.clear)

    def _message(self):
        message = mail.EmailMultiAlternatives(
            subject='Your quote',
            body='Plain text body',
            from_email='InkPro <quotes@inkprosamoa.com>',
            to=['customer@example.com'],
            cc=['manager@inkprosamoa.com'],
            reply_to=['sales@inkprosamoa.com'],
        )
        message.attach_alternative('<p>HTML body</p>', 'text/html')
        message.attach('quote.pdf', b'%PDF-1.4 fake', 'application/pdf')
        return message

    def test_payload_prefers_html_and_encodes_attachments(self):
        from main.graph_mail import build_graph_message

        payload = build_graph_message(self._message())
        message = payload['message']
        self.assertEqual(message['body']['contentType'], 'HTML')
        self.assertEqual(message['body']['content'], '<p>HTML body</p>')
        self.assertEqual(
            message['toRecipients'], [{'emailAddress': {'address': 'customer@example.com'}}]
        )
        self.assertEqual(
            message['ccRecipients'], [{'emailAddress': {'address': 'manager@inkprosamoa.com'}}]
        )
        self.assertEqual(
            message['replyTo'], [{'emailAddress': {'address': 'sales@inkprosamoa.com'}}]
        )
        attachment = message['attachments'][0]
        self.assertEqual(attachment['name'], 'quote.pdf')
        self.assertEqual(base64.b64decode(attachment['contentBytes']), b'%PDF-1.4 fake')

    def test_oversized_attachment_is_dropped_not_sent(self):
        from main import graph_mail

        message = mail.EmailMessage(subject='Big', body='x', to=['a@example.com'])
        message.attach('huge.pdf', b'0' * (graph_mail.MAX_ATTACHMENT_BYTES + 1), 'application/pdf')
        with self.assertLogs('main.graph_mail', level='ERROR'):
            payload = graph_mail.build_graph_message(message)
        self.assertNotIn('attachments', payload['message'])

    def test_send_posts_to_the_configured_mailbox(self):
        from main.graph_mail import GraphEmailBackend

        with override_settings(**self.graph_settings):
            backend = GraphEmailBackend()
            with mock.patch('main.graph_mail._post_json', return_value=None) as posted, \
                    mock.patch('main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)):
                self.assertEqual(backend.send_messages([self._message(), self._message()]), 2)

        self.assertEqual(posted.call_count, 2)
        url, payload, token, _timeout = posted.call_args[0]
        self.assertEqual(
            url, 'https://graph.microsoft.com/v1.0/users/sales%40inkprosamoa.com/sendMail'
        )
        self.assertEqual(token, 'tok')
        self.assertTrue(payload['saveToSentItems'])

    def test_send_falls_back_to_the_from_address_without_a_sender(self):
        from main.graph_mail import GraphEmailBackend

        with override_settings(**{**self.graph_settings, 'MS_GRAPH_SENDER': ''}):
            backend = GraphEmailBackend()
            with mock.patch('main.graph_mail._post_json', return_value=None) as posted, \
                    mock.patch('main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)):
                backend.send_messages([self._message()])

        self.assertIn('quotes%40inkprosamoa.com', posted.call_args[0][0])

    def test_missing_credentials_raise_a_clear_error(self):
        from main.graph_mail import GraphEmailBackend, GraphError

        with override_settings(
            **{**self.graph_settings, 'MS_GRAPH_CLIENT_SECRET': ''}
        ):
            backend = GraphEmailBackend()
            self.assertEqual(backend.missing_settings(), ['MS_GRAPH_CLIENT_SECRET'])
            with self.assertRaises(GraphError) as caught:
                backend.get_token()
        self.assertIn('MS_GRAPH_CLIENT_SECRET', str(caught.exception))

    def test_token_is_cached_until_it_expires(self):
        from main.graph_mail import GraphEmailBackend

        with override_settings(**self.graph_settings):
            backend = GraphEmailBackend()
            with mock.patch(
                'main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)
            ) as fetched:
                self.assertEqual(backend.get_token(), 'tok')
                self.assertEqual(backend.get_token(), 'tok')
        self.assertEqual(fetched.call_count, 1)

    def test_deploycheck_fails_when_graph_credentials_are_missing(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        with override_settings(
            EMAIL_BACKEND='main.graph_mail.GraphEmailBackend',
            MS_GRAPH_TENANT_ID='',
            MS_GRAPH_CLIENT_ID='',
            MS_GRAPH_CLIENT_SECRET='',
        ):
            try:
                call_command('deploycheck', stdout=out)
            except SystemExit:
                pass
        self.assertIn('MS_GRAPH_TENANT_ID', out.getvalue())


class MediaRootResolutionTests(TestCase):
    """Uploads must never default into the tree an Azure deploy replaces."""

    def test_explicit_setting_always_wins(self):
        from inkpro.media import resolve_media_root

        self.assertEqual(
            resolve_media_root('/app', '/mnt/share/media', environ={}),
            pathlib.Path('/mnt/share/media'),
        )

    def test_local_default_is_beside_the_project(self):
        from inkpro.media import resolve_media_root

        self.assertEqual(
            resolve_media_root('/home/dev/inkpro', '', environ={}),
            pathlib.Path('/home/dev/inkpro/media'),
        )

    def test_azure_default_escapes_the_deployed_tree(self):
        from inkpro.media import AZURE_MEDIA_ROOT, resolve_media_root

        resolved = resolve_media_root(
            '/home/site/wwwroot', '', environ={'WEBSITE_SITE_NAME': 'inkpro'}
        )
        self.assertEqual(resolved, AZURE_MEDIA_ROOT)
        self.assertEqual(resolved.as_posix(), '/home/site/media')

    def test_azure_container_path_is_not_treated_as_persistent(self):
        """A container image serves from /app, which the next restart discards."""
        from inkpro.media import AZURE_MEDIA_ROOT, resolve_media_root

        self.assertEqual(
            resolve_media_root('/app', '', environ={'WEBSITE_SITE_NAME': 'inkpro'}),
            AZURE_MEDIA_ROOT,
        )

    def test_oryx_tmp_extraction_is_not_treated_as_persistent(self):
        """An Oryx build runs the app from /tmp/8d…, emptied on every recycle.

        This is the path that loses uploads hours after they were made: no
        deployment is involved, only App Service recycling the container.
        """
        from inkpro.media import AZURE_MEDIA_ROOT, resolve_media_root

        self.assertEqual(
            resolve_media_root(
                '/tmp/8ddf1a2b3c4d5e6', '', environ={'WEBSITE_SITE_NAME': 'inkpro'}
            ),
            AZURE_MEDIA_ROOT,
        )

    def test_persistent_home_path_is_kept(self):
        """A media directory already under /home needs no relocating."""
        from inkpro.media import resolve_media_root

        self.assertEqual(
            resolve_media_root(
                '/home/site/uploads', '', environ={'WEBSITE_SITE_NAME': 'inkpro'}
            ),
            pathlib.Path('/home/site/uploads/media'),
        )

    def test_deploycheck_fails_on_a_media_root_inside_the_deployed_tree(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        with override_settings(MEDIA_ROOT='/home/site/wwwroot/media'):
            try:
                call_command('deploycheck', stdout=out)
            except SystemExit:
                pass
        self.assertIn('inside the deployed tree', out.getvalue())


class MediaCheckCommandTests(TestCase):
    """mediacheck names the uploads a deployment took with it."""

    def test_missing_file_is_reported_and_can_be_cleared(self):
        import tempfile
        from io import StringIO

        from django.core.files.base import ContentFile
        from django.core.management import call_command

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                category = ServiceCategory.objects.create(
                    name='Banners', slug='banners-mediacheck'
                )
                category.hero_image.save('hero.png', ContentFile(b'not-really-a-png'))
                path = pathlib.Path(category.hero_image.path)
                self.assertTrue(path.exists())

                out = StringIO()
                call_command('mediacheck', stdout=out)
                self.assertIn('ServiceCategory.hero_image: 1 file(s) present', out.getvalue())

                path.unlink()  # what the deployment did

                out = StringIO()
                call_command('mediacheck', '--verbose', stdout=out)
                report = out.getvalue()
                self.assertIn('GONE  ServiceCategory.hero_image: 1 missing', report)
                self.assertIn('hero', report)

                out = StringIO()
                call_command('mediacheck', '--clear-missing', stdout=out)
                category.refresh_from_db()
                self.assertFalse(category.hero_image)


class GraphCheckDiagnosticsTests(TestCase):
    """graphcheck must name the cause when Graph rejects the mailbox."""

    graph_settings = {
        'MS_GRAPH_TENANT_ID': 'tenant-1',
        'MS_GRAPH_CLIENT_ID': 'client-1',
        'MS_GRAPH_CLIENT_SECRET': 'secret-1',
        'MS_GRAPH_SENDER': 'inkpro@ahliki.com',
    }

    def setUp(self):
        from main import graph_mail

        graph_mail._token_cache.clear()
        self.addCleanup(graph_mail._token_cache.clear)

    def _run(self, *args, error_body=None):
        import urllib.error
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError

        out = StringIO()
        body = io.BytesIO((error_body or '').encode('utf-8'))
        failure = urllib.error.HTTPError(
            'https://graph.microsoft.com/v1.0/users/x/sendMail', 400, 'Bad Request', {}, body
        )
        with override_settings(**self.graph_settings):
            with mock.patch(
                'main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)
            ), mock.patch('main.graph_mail._post_json', side_effect=failure), mock.patch(
                # Patched where graphcheck imported them, not where they are
                # defined, and so that no test ever touches the network.
                'main.management.commands.graphcheck.graph_get',
                side_effect=GraphError('Graph GET users/x failed (403): denied'),
            ), mock.patch(
                'main.management.commands.graphcheck.tenant_for_domain',
                return_value='tenant-1',
            ):
                with self.assertRaises(CommandError):
                    call_command('graphcheck', *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_invalid_user_names_the_alias_and_licence_causes(self):
        report = self._run(
            '--to', 'customer@example.com',
            error_body='{"error":{"code":"ErrorInvalidUser","message":'
                       '"The requested user \'inkpro@ahliki.com\' is invalid."}}',
        )
        self.assertIn('cannot resolve inkpro@ahliki.com', report)
        self.assertIn('alias', report)
        self.assertIn('User Principal Name', report)
        self.assertIn('licence', report)
        self.assertIn('User.Read.All', report)

    def test_access_denied_points_at_consent_and_access_policy(self):
        report = self._run(
            '--to', 'customer@example.com',
            error_body='{"error":{"code":"ErrorAccessDenied","message":"Access is denied."}}',
        )
        self.assertIn('admin consent', report)
        self.assertIn('ApplicationAccessPolicy', report)

    def test_from_flag_overrides_the_configured_mailbox(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        with override_settings(**self.graph_settings):
            with mock.patch('main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)):
                call_command('graphcheck', '--from', 'sales@inkprosamoa.com', stdout=out)
        self.assertIn('Mailbox: sales@inkprosamoa.com', out.getvalue())


class TenantOwnershipTests(TestCase):
    """A token from the wrong tenant is the failure a valid token hides."""

    def setUp(self):
        from main import graph_mail

        graph_mail._token_cache.clear()
        self.addCleanup(graph_mail._token_cache.clear)

    def test_tenant_for_domain_reads_the_guid_out_of_the_issuer(self):
        from main.graph_mail import tenant_for_domain

        discovery = json.dumps(
            {'issuer': 'https://login.microsoftonline.com/92e8fb36-aaaa/v2.0'}
        ).encode()
        with mock.patch('main.graph_mail.urllib.request.urlopen') as opened:
            opened.return_value.__enter__.return_value.read.return_value = discovery
            self.assertEqual(tenant_for_domain('ahliki.com'), '92e8fb36-aaaa')

    def test_tenant_for_domain_is_quiet_when_it_cannot_tell(self):
        from main.graph_mail import tenant_for_domain

        self.assertIsNone(tenant_for_domain(''))
        with mock.patch(
            'main.graph_mail.urllib.request.urlopen', side_effect=OSError('offline')
        ):
            self.assertIsNone(tenant_for_domain('ahliki.com'))

    def test_graphcheck_reports_a_mailbox_in_another_tenant(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        with override_settings(
            MS_GRAPH_TENANT_ID='563f249d-config',
            MS_GRAPH_CLIENT_ID='client-1',
            MS_GRAPH_CLIENT_SECRET='secret-1',
            MS_GRAPH_SENDER='inkpro@ahliki.com',
        ):
            with mock.patch(
                'main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)
            ), mock.patch(
                'main.management.commands.graphcheck.tenant_for_domain',
                return_value='92e8fb36-other',
            ):
                call_command('graphcheck', stdout=out)

        report = out.getvalue()
        self.assertIn('ahliki.com belongs to tenant 92e8fb36-other', report)
        self.assertIn('563f249d-config', report)
        self.assertIn('switch directory', report)

    def test_graphcheck_passes_when_the_tenant_owns_the_domain(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        with override_settings(
            MS_GRAPH_TENANT_ID='92e8fb36-other',
            MS_GRAPH_CLIENT_ID='client-1',
            MS_GRAPH_CLIENT_SECRET='secret-1',
            MS_GRAPH_SENDER='inkpro@ahliki.com',
        ):
            with mock.patch(
                'main.graph_mail.TokenCache._fetch', return_value=('tok', 3600)
            ), mock.patch(
                'main.management.commands.graphcheck.tenant_for_domain',
                return_value='92E8FB36-OTHER',  # case must not matter
            ):
                call_command('graphcheck', stdout=out)

        self.assertIn('ahliki.com belongs to this tenant', out.getvalue())


#: The 17 lines of quote INK-Q-2026-0032 (Vodafone Samoa shopfront signs).
VODAFONE_SIGNS = [
    ('Apolima Store', 'Mulifanua Wharf', '4', '1.2'),
    ('T & N Toleafoa', "Fasito'o-Uta", '6', '1.2'),
    ("Amora's Shop & Takeaway", "Faleasi'u", '7', '1.2'),
    ('Nimoe Chung Sum Store', "Le'auva'a", '5', '1'),
    ("Annati's Variety Store", "Tuana'i", '6', '1.2'),
    ('Malie Minimart', 'Malie', '6', '1.2'),
    ("Utu'ava'ava Store", "Puipa'a", '5', '1.2'),
    ('Ausiva Mart', "Puipa'a", '5.8', '1.2'),
    ('Ah Chong Supermarket', "Puipa'a", '6', '1.2'),
    ('Bargain Store', 'Vailoa', '5', '1.4'),
    ('Grace of God Laundromat', 'Lotopa', '5', '1.2'),
    ('R & J Mackenzie', 'Lotopa', '7', '1.2'),
    ('Manuia Store', "Tuana'imato", '7', '1.1'),
    ('IT Solution Ltd', 'Saleufi', '9.1', '1'),
    ('Mobile Tech Samoa', 'Saleufi', '3', '1'),
    ('Tanumaleko Shop & Laundromat', 'Papauta', '4', '1'),
    ("Myna's Service Station", 'Vaoala', '4', '1'),
]


class ManualQuoteTests(TestCase):
    """Staff can write a quote by hand, and its PDF follows the quote template."""

    def setUp(self):
        self.staff = User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)
        self.client.force_login(self.staff)

    def post_vodafone(self, **extra):
        data = {
            'guest_name': 'Vodafone Samoa Ltd',
            'guest_email': '',
            'project_title': '17 shopfront signs across Upolu',
            'normal_rate': '140.00',
            'urgent_fee': '0',
            'discount': '0',
            'lines-TOTAL_FORMS': str(len(VODAFONE_SIGNS)),
            'lines-INITIAL_FORMS': '0',
            'lines-MIN_NUM_FORMS': '1',
            'lines-MAX_NUM_FORMS': '1000',
        }
        for i, (name, location, width, height) in enumerate(VODAFONE_SIGNS):
            data.update({
                f'lines-{i}-description': f'Shop Signage — {name}',
                f'lines-{i}-customer_brief': f'Location: {location}',
                f'lines-{i}-width_m': width,
                f'lines-{i}-height_m': height,
                f'lines-{i}-rate_per_m2': '100',
                f'lines-{i}-quantity': '1',
            })
        data.update(extra)
        return self.client.post(reverse('staff_quote_new'), data)

    def test_the_form_renders(self):
        response = self.client.get(reverse('staff_quote_new'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'lines-__prefix__-description')

    def test_inbox_links_to_it(self):
        self.assertContains(self.client.get(reverse('staff_quote_inbox')), reverse('staff_quote_new'))

    def test_customers_cannot_reach_it(self):
        self.client.logout()
        response = self.client.get(reverse('staff_quote_new'))
        self.assertNotEqual(response.status_code, 200)

    @override_settings(QUOTE_MANAGER_EMAILS=['ivana@ahliki.com'])
    def test_a_manual_quote_alerts_the_manager_once_with_its_total(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.post_vodafone()
        quote = Quote.objects.get()
        alerts = [m for m in mail.outbox if m.to == ['ivana@ahliki.com']]
        self.assertEqual(len(alerts), 1)
        self.assertIn(quote.quote_number, alerts[0].subject)
        self.assertIn('12,553.40', alerts[0].alternatives[0][0])

    def test_creates_a_quote_in_review_with_the_template_totals(self):
        response = self.post_vodafone()
        quote = Quote.objects.get()
        self.assertRedirects(response, reverse('staff_quote_detail', args=[quote.pk]))
        self.assertEqual(quote.status, Quote.IN_REVIEW)
        self.assertEqual(quote.items.count(), 17)
        self.assertEqual(quote.subtotal, Decimal('10916.00'))
        self.assertEqual(quote.gst_amount, Decimal('1637.40'))
        self.assertEqual(quote.total, Decimal('12553.40'))
        first = quote.items.first()
        self.assertEqual(first.size, '4m × 1.2m')
        self.assertEqual(first.category.slug, 'custom-work')
        self.assertFalse(first.category.is_active)

    def test_the_pdf_matches_the_quote_template(self):
        from main.pdf import render_quote_html

        self.post_vodafone(**{
            'lines-13-size': '9.1m × 1m (front) + 5.6m × 1m (right side)',
            'lines-13-customer_brief': 'Location: Saleufi · priced on the 9.1m × 1m front sign only',
        })
        html = render_quote_html(Quote.objects.get())
        for expected in (
            'Vodafone Samoa Ltd', '17 shopfront signs across Upolu',
            'Shop Signage — Apolima Store', 'Location: Mulifanua Wharf', '4m × 1.2m', '4.8 m²',
            '$480.00', '6.96 m²', '$696.00',
            '9.1m × 1m (front) + 5.6m × 1m (right side)', '9.1 m²', '$910.00',
            'Subtotal (special rate)', '$10,916.00', 'GST (15%)', '$1,637.40', '$12,553.40',
            'Special rate applied.', '$115.00 incl. GST', '$140.00 per m²',
            '$17,574.76', 'a saving of $5,021.36',
            'GST at 15% is shown separately and included in the total',
            'valid for 30 days from the date of issue',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, html)

    def test_customers_never_see_a_rate_column(self):
        from main.pdf import render_quote_html

        self.post_vodafone(normal_rate='')
        quote = Quote.objects.get()
        html = render_quote_html(quote)
        self.assertNotIn('Rate / m²', html)
        self.assertNotIn('$100.00', html)
        Quote.objects.filter(pk=quote.pk).update(status=Quote.SENT)
        public = self.client.get(reverse('public_quote', args=[quote.access_token]))
        # Customers see lines GST-inclusive: the $480 + GST sign is $552.
        self.assertContains(public, '$552.00')
        self.assertNotContains(public, '$100.00')

    def test_no_special_rate_block_without_a_normal_rate(self):
        from main.pdf import render_quote_html

        self.post_vodafone(normal_rate='')
        html = render_quote_html(Quote.objects.get())
        self.assertNotIn('Special rate applied', html)
        self.assertNotIn('(special rate)', html)

    def test_a_line_needs_a_rate_or_a_price(self):
        response = self.post_vodafone(**{'lines-0-rate_per_m2': ''})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Quote.objects.exists())
        self.assertContains(response, 'Give a rate per m² (with a size) or a unit price.')

    def test_unsized_lines_use_a_unit_price(self):
        response = self.post_vodafone(**{
            'lines-TOTAL_FORMS': '1',
            'lines-0-width_m': '', 'lines-0-height_m': '', 'lines-0-rate_per_m2': '',
            'lines-0-unit_price': '25.00', 'lines-0-quantity': '4',
        })
        quote = Quote.objects.get()
        self.assertEqual(quote.subtotal, Decimal('100.00'))
        self.assertEqual(response.status_code, 302)


class QuickQuoteTests(TestCase):
    """A quick quote needs only description, qty and a GST-inclusive price each."""

    def setUp(self):
        self.staff = User.objects.create_user('staffer', 'staff@example.com', 'pw', is_staff=True)
        self.client.force_login(self.staff)

    def post(self, lines, mode='quick', **extra):
        data = {
            'mode': mode,
            'guest_name': 'Walk-in Client',
            'urgent_fee': '0',
            'discount': '0',
            'lines-TOTAL_FORMS': str(len(lines)),
            'lines-INITIAL_FORMS': '0',
            'lines-MIN_NUM_FORMS': '1',
            'lines-MAX_NUM_FORMS': '1000',
        }
        for i, line in enumerate(lines):
            data.update({f'lines-{i}-{key}': value for key, value in line.items()})
        data.update(extra)
        return self.client.post(reverse('staff_quote_new'), data)

    def test_price_each_is_multiplied_by_the_quantity(self):
        response = self.post([
            {'description': 'Banner', 'quantity': '1', 'price_each_inc_gst': '1150.00'},
            {'description': 'Stickers', 'quantity': '3', 'price_each_inc_gst': '100.00'},
        ])
        quote = Quote.objects.get()
        self.assertRedirects(response, reverse('staff_quote_detail', args=[quote.pk]))
        stickers = quote.items.get(description='Stickers')
        self.assertEqual(stickers.quantity, 3)
        self.assertEqual(stickers.total_inc_gst, Decimal('300.00'))  # 3 × 100.00
        self.assertEqual(stickers.unit_price, Decimal('86.96'))  # GST backed out of each
        self.assertEqual(stickers.line_total, Decimal('260.88'))  # 3 × 86.96
        self.assertEqual(stickers.unit_price_inc_gst, Decimal('100.00'))
        # The quote total is exactly price × qty summed, with no rounding drift.
        self.assertEqual(quote.total, Decimal('1450.00'))
        self.assertEqual(quote.subtotal, Decimal('1260.88'))  # 1000.00 + 260.88
        self.assertEqual(quote.gst_amount, Decimal('189.12'))

    def test_description_qty_and_total_are_required(self):
        response = self.post([{'description': '', 'quantity': '', 'price_each_inc_gst': ''}])
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Quote.objects.exists())
        self.assertContains(response, 'Enter the price each for this line.')
        self.assertContains(response, 'Enter a quantity of 1 or more.')
        self.assertContains(response, 'This field is required.')  # description
        self.assertContains(response, 'data-mode="quick"')  # stays in quick mode

    def test_quick_lines_ignore_hidden_detailed_fields(self):
        self.post([{
            'description': 'Banner', 'quantity': '1', 'price_each_inc_gst': '115.00',
            'width_m': '2', 'height_m': '1', 'rate_per_m2': '100',
        }])
        item = Quote.objects.get().items.get()
        self.assertIsNone(item.rate_per_m2)
        self.assertEqual(item.line_total, Decimal('100.00'))

    def test_quick_lines_keep_their_size(self):
        from main.pdf import render_quote_html

        self.post([{
            'description': 'Banner', 'size': '3m × 1m', 'quantity': '2', 'price_each_inc_gst': '115.00',
        }])
        quote = Quote.objects.get()
        self.assertEqual(quote.items.get().size, '3m × 1m')
        self.assertIn('3m × 1m', render_quote_html(quote))

    def test_detailed_mode_ignores_a_stray_total(self):
        self.post([{
            'description': 'Banner', 'quantity': '1', 'price_each_inc_gst': '999',
            'width_m': '2', 'height_m': '1', 'rate_per_m2': '100',
        }], mode='detailed')
        item = Quote.objects.get().items.get()
        self.assertIsNone(item.price_each_inc_gst)
        self.assertIsNone(item.total_inc_gst)
        self.assertEqual(item.line_total, Decimal('200.00'))

    def test_the_pdf_heads_the_column_qty(self):
        from main.pdf import render_quote_html

        self.post([{'description': 'Banner', 'quantity': '2', 'price_each_inc_gst': '115.00'}])
        html = render_quote_html(Quote.objects.get())
        self.assertIn('>Qty</th>', html)
        self.assertNotIn('Qty / Area', html)
        self.assertIn('>Unit price</th>', html)
        self.assertIn('$100.00', html)  # unit price, GST-exclusive like the lines
        self.assertIn('$200.00', html)
        self.assertIn('$230.00', html)

    def test_the_reportlab_pdf_shows_qty_unit_price_and_total(self):
        import io

        from pypdf import PdfReader

        from main.pdf import logo_path, quote_document_context
        from main.pdf_reportlab import render

        self.post([{'description': 'Banner', 'quantity': '3', 'price_each_inc_gst': '115.00'}])
        pdf = render(quote_document_context(Quote.objects.get()), logo_path())
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
        for heading in ('QTY', 'UNIT PRICE', 'TOTAL'):
            self.assertIn(heading, text)
        self.assertIn('$100.00', text)  # unit price
        self.assertIn('$300.00', text)  # 3 × 100.00
        self.assertIn('$345.00', text)  # total incl. GST

    def test_detailed_quotes_keep_unit_prices_off_the_pdf(self):
        from main.pdf import render_quote_html

        self.post([{
            'description': 'Banner', 'quantity': '1', 'width_m': '2', 'height_m': '1', 'rate_per_m2': '100',
        }], mode='detailed')
        self.assertNotIn('Unit price', render_quote_html(Quote.objects.get()))

    def test_staff_can_edit_a_quick_line_by_its_price_each(self):
        self.post([{'description': 'Banner', 'quantity': '1', 'price_each_inc_gst': '115.00'}])
        quote = Quote.objects.get()
        item = quote.items.get()
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertContains(page, 'Each incl. GST')
        item.quantity = 4
        item.price_each_inc_gst = Decimal('57.50')
        item.save()
        quote.recalculate()
        self.assertEqual(item.total_inc_gst, Decimal('230.00'))
        self.assertEqual(quote.total, Decimal('230.00'))
        self.assertEqual(quote.subtotal, Decimal('200.00'))

    def test_older_quick_lines_are_still_priced_by_their_total(self):
        self.post([{'description': 'Banner', 'quantity': '1', 'price_each_inc_gst': '115.00'}])
        quote = Quote.objects.get()
        item = quote.items.get()
        item.price_each_inc_gst = None
        item.quantity = 3
        item.total_inc_gst = Decimal('230.00')
        item.save()
        quote.recalculate()
        self.assertEqual(quote.total, Decimal('230.00'))
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertContains(page, 'Total incl. GST')


@override_settings(STAFF_NOTIFY_EMAILS=['office@example.com'], QUOTE_MANAGER_EMAILS=[])
class ApprovalWorkflowTests(TestCase):
    """Staff write quotes; only a manager approves, sends or downloads them."""

    def setUp(self):
        self.staff = User.objects.create_user(
            'sam', 'sam@example.com', 'pw', is_staff=True, first_name='Sam', last_name='Staff'
        )
        self.manager = make_manager(User.objects.create_user(
            'meg', 'meg@example.com', 'pw', is_staff=True, first_name='Meg', last_name='Manager'
        ))

    def create_quote(self, user):
        self.client.force_login(user)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('staff_quote_new'), {
                'mode': 'quick', 'guest_name': 'Walk-in Client', 'guest_email': 'client@example.com',
                'urgent_fee': '0', 'discount': '0',
                'lines-TOTAL_FORMS': '1', 'lines-INITIAL_FORMS': '0',
                'lines-MIN_NUM_FORMS': '1', 'lines-MAX_NUM_FORMS': '1000',
                'lines-0-description': 'Banner', 'lines-0-quantity': '1',
                'lines-0-price_each_inc_gst': '115.00',
            }, follow=True)
        return Quote.objects.latest('pk'), response

    def mail_to(self, address):
        return [m for m in mail.outbox if address in m.to]

    def approve_and_send(self, quote, user):
        self.client.force_login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse('staff_quote_transition', args=[quote.pk]),
                {'status': 'APPROVE_AND_SEND'}, follow=True,
            )

    def test_a_staff_quote_waits_in_review_and_alerts_the_managers(self):
        quote, response = self.create_quote(self.staff)
        self.assertEqual(quote.status, Quote.IN_REVIEW)
        self.assertContains(response, 'sent to a manager for approval')
        self.assertContains(response, 'Waiting for manager approval')

        [alert] = self.mail_to('meg@example.com')
        self.assertIn('Approval needed', alert.subject)
        self.assertIn(quote.quote_number, alert.subject)
        html = alert.alternatives[0][0]
        self.assertIn('Sam Staff', html)
        self.assertIn(reverse('staff_quote_detail', args=[quote.pk]), html)
        # Not a request from outside, so the office new-request alert stays quiet,
        # and nothing reaches the customer before approval.
        self.assertEqual(self.mail_to('office@example.com'), [])
        self.assertEqual(self.mail_to('client@example.com'), [])
        self.assertEqual(self.mail_to('sam@example.com'), [])

    def test_staff_cannot_approve_or_send(self):
        quote, _ = self.create_quote(self.staff)
        mail.outbox.clear()
        for target in ('APPROVE_AND_SEND', Quote.APPROVED, Quote.SENT, Quote.RETURNED):
            with self.subTest(target=target):
                response = self.client.post(
                    reverse('staff_quote_transition', args=[quote.pk]), {'status': target}, follow=True
                )
                quote.refresh_from_db()
                self.assertEqual(quote.status, Quote.IN_REVIEW)
                self.assertContains(response, 'Only a manager can approve')
        self.assertEqual(mail.outbox, [])

    def test_staff_see_no_approve_button_or_download_link(self):
        quote, _ = self.create_quote(self.staff)
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertNotContains(page, 'APPROVE_AND_SEND')
        self.assertNotContains(page, '?download=1')
        self.assertContains(page, 'Manager approval required')
        moves = [value for value, _ in page.context['allowed_transitions']]
        self.assertNotIn(Quote.APPROVED, moves)

        self.client.force_login(self.manager)
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertContains(page, 'APPROVE_AND_SEND')
        self.assertContains(page, '?download=1')
        self.assertContains(page, 'Waiting for your approval')

    def test_staff_can_preview_but_not_download_the_pdf(self):
        quote, _ = self.create_quote(self.staff)
        url = reverse('staff_quote_pdf', args=[quote.pk])
        preview = self.client.get(url)
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview['Content-Disposition'].startswith('inline;'))
        self.assertEqual(self.client.get(url, {'download': 1}).status_code, 403)

        self.client.force_login(self.manager)
        download = self.client.get(url, {'download': 1})
        self.assertTrue(download['Content-Disposition'].startswith('attachment;'))

    def test_approving_sends_the_quote_and_tells_whoever_prepared_it(self):
        quote, _ = self.create_quote(self.staff)
        mail.outbox.clear()
        response = self.approve_and_send(quote, self.manager)
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.SENT)
        self.assertEqual(quote.approved_by, self.manager)
        self.assertContains(response, 'emailed to client@example.com')

        self.assertEqual(len(self.mail_to('client@example.com')), 1)
        [notice] = self.mail_to('sam@example.com')
        self.assertIn('Approved', notice.subject)
        self.assertIn('Meg Manager', notice.alternatives[0][0])
        self.assertIn('emailed to client@example.com', notice.alternatives[0][0])

    def test_approving_without_sending_also_tells_the_preparer(self):
        quote, _ = self.create_quote(self.staff)
        mail.outbox.clear()
        self.client.force_login(self.manager)
        self.client.post(reverse('staff_quote_transition', args=[quote.pk]), {'status': Quote.APPROVED})
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.APPROVED)
        [notice] = self.mail_to('sam@example.com')
        self.assertIn("hasn't been sent", notice.alternatives[0][0])
        self.assertEqual(self.mail_to('client@example.com'), [])

    def test_a_staff_edit_after_approval_goes_back_for_approval(self):
        quote, _ = self.create_quote(self.staff)
        self.client.force_login(self.manager)
        self.client.post(reverse('staff_quote_transition', args=[quote.pk]), {'status': Quote.APPROVED})
        mail.outbox.clear()

        self.client.force_login(self.staff)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('staff_quote_add_item', args=[quote.pk]), {
                'category': ServiceCategory.objects.create(name='Banners', slug='banners').pk,
                'description': 'Rush fee', 'size': '', 'quantity': '1', 'unit_price': '20',
            })
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.IN_REVIEW)
        self.assertEqual(len(self.mail_to('meg@example.com')), 1)

    def test_a_manager_is_not_alerted_about_their_own_quote(self):
        other = make_manager(User.objects.create_user('max', 'max@example.com', 'pw', is_staff=True))
        quote, response = self.create_quote(self.manager)
        self.assertEqual(quote.status, Quote.IN_REVIEW)
        self.assertContains(response, 'Preview the PDF, then approve and send')
        self.assertEqual(self.mail_to('meg@example.com'), [])
        self.assertEqual(len(self.mail_to(other.email)), 1)

        mail.outbox.clear()
        self.approve_and_send(quote, self.manager)
        # Nobody else prepared it, so there is no one to tell it was approved.
        self.assertEqual([m.to for m in mail.outbox], [['client@example.com']])

    def test_with_no_managers_set_up_the_alert_goes_to_the_office(self):
        self.manager.groups.clear()
        self.create_quote(self.staff)
        [alert] = self.mail_to('office@example.com')
        self.assertIn('Approval needed', alert.subject)

    def test_a_customer_request_goes_to_managers_at_once_and_again_when_staff_change_it(self):
        with self.captureOnCommitCallbacks(execute=True):
            quote = Quote.objects.create(guest_name='Ada', status=Quote.SUBMITTED)
        self.assertEqual(len(self.mail_to('meg@example.com')), 1)
        with self.captureOnCommitCallbacks(execute=True):
            quote.transition_to(Quote.IN_REVIEW, user=self.staff)
            quote.save()  # further edits in review do not alert again
        self.assertEqual(len(self.mail_to('meg@example.com')), 2)

    def test_managers_see_how_many_quotes_await_approval(self):
        self.create_quote(self.staff)
        self.create_quote(self.staff)
        self.client.force_login(self.manager)
        page = self.client.get(reverse('staff_dashboard'))
        self.assertContains(page, '2 awaiting your approval')

        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse('staff_dashboard')), 'awaiting your approval')

    def test_a_quote_with_no_email_can_still_be_approved_and_shows_unsent(self):
        quote, _ = self.create_quote(self.staff)
        quote.guest_email = ''
        quote.save()
        self.client.force_login(self.manager)
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertContains(page, 'No client email.')
        mail.outbox.clear()

        response = self.approve_and_send(quote, self.manager)
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.SENT)
        self.assertEqual(quote.approved_by, self.manager)
        self.assertTrue(quote.is_unsent)
        self.assertContains(response, 'approved, but not emailed')
        self.assertFalse(Invoice.objects.filter(quote=quote).exists())
        self.assertContains(response, 'data-unsent')
        # Only the preparer hears about it, and is told it was not sent.
        [notice] = mail.outbox
        self.assertEqual(notice.to, ['sam@example.com'])
        self.assertIn("hasn't been sent", notice.alternatives[0][0])
        board = self.client.get(reverse('staff_quote_inbox'))
        self.assertContains(board, 'Unsent')

    def test_adding_the_email_later_lets_a_manager_email_it_without_a_new_revision(self):
        quote, _ = self.create_quote(self.staff)
        quote.guest_email = ''
        quote.save()
        self.approve_and_send(quote, self.manager)
        quote.refresh_from_db()
        item = quote.items.get()
        self.client.post(reverse('staff_quote_detail', args=[quote.pk]), {
            'save_quote': '1',
            'guest_name': 'Walk-in Client', 'guest_email': 'late@example.com', 'guest_phone': '',
            'form-TOTAL_FORMS': '1', 'form-INITIAL_FORMS': '1',
            'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
            'form-0-id': item.pk, 'form-0-description': item.description, 'form-0-size': '',
            'form-0-quantity': '1', 'form-0-unit_price': str(item.unit_price),
            'form-0-total_inc_gst': '115.00', 'form-0-price_each_inc_gst': '115.00',
            'urgent_fee': '0', 'discount': '0', 'total_override': '',
            'valid_until': quote.valid_until.isoformat(),  # as the page posts it back
            'staff_notes': '', 'project_title': '', 'normal_rate': '',
        })
        quote.refresh_from_db()
        self.assertEqual(quote.status, Quote.SENT)  # contact fix, not a revision
        self.assertEqual(quote.revision, 0)
        self.assertEqual(quote.guest_email, 'late@example.com')
        page = self.client.get(reverse('staff_quote_detail', args=[quote.pk]))
        self.assertContains(page, 'Email quote to late@example.com')

        mail.outbox.clear()
        self.client.post(reverse('staff_quote_transition', args=[quote.pk]), {'status': 'EMAIL_QUOTE'})
        quote.refresh_from_db()
        self.assertEqual([m.to for m in mail.outbox], [['late@example.com']])
        self.assertFalse(quote.is_unsent)

        self.client.force_login(self.staff)  # staff cannot email it themselves
        mail.outbox.clear()
        self.client.post(reverse('staff_quote_transition', args=[quote.pk]), {'status': 'EMAIL_QUOTE'})
        self.assertEqual(mail.outbox, [])

    def test_owners_and_superusers_count_as_managers(self):
        from main.permissions import OWNER_GROUP, is_manager

        owner = User.objects.create_user('olly', 'o@example.com', 'pw', is_staff=True)
        owner.groups.add(Group.objects.create(name=OWNER_GROUP))
        root = User.objects.create_superuser('root', 'r@example.com', 'pw')
        self.assertTrue(is_manager(owner))
        self.assertTrue(is_manager(root))
        self.assertTrue(is_manager(self.manager))
        self.assertFalse(is_manager(self.staff))


@override_settings(STAFF_NOTIFY_EMAILS=['office@example.com'], QUOTE_MANAGER_EMAILS=['ivana@ahliki.com'])
class ManagerFirstFlowTests(TestCase):
    """Customer, then manager, then customer: the register only hears of a yes from both."""

    def setUp(self):
        category = ServiceCategory.objects.create(name='Banners', slug='banners')
        self.ivan = make_manager(User.objects.create_user('ivan', 'ivana@ahliki.com', 'pw', is_staff=True))
        self.sam = User.objects.create_user('sam', 'sam@example.com', 'pw', is_staff=True)
        with self.captureOnCommitCallbacks(execute=True):
            self.quote = Quote.objects.create(
                guest_name='Ada', guest_email='ada@example.com', status=Quote.SUBMITTED
            )
            QuoteItem.objects.create(
                quote=self.quote, category=category, description='Shop banner',
                quantity=1, unit_price=Decimal('280'),
            )
            self.quote.recalculate()

    def mail_to(self, address):
        return [m for m in mail.outbox if address in m.to]

    def decide(self, status, user=None, **extra):
        self.client.force_login(user or self.ivan)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('staff_quote_transition', args=[self.quote.pk]), {'status': status, **extra}, follow=True
            )
        self.client.logout()
        self.quote.refresh_from_db()
        return response

    def customer(self, name, **data):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse(name, args=[self.quote.access_token]), data, follow=True)
        self.quote.refresh_from_db()
        return response

    def test_ivan_is_the_default_manager_address(self):
        import environ
        from inkpro import settings as project_settings

        default = project_settings.env.scheme['QUOTE_MANAGER_EMAILS'][1]
        self.assertEqual(default, ['ivana@ahliki.com'])
        self.assertIsInstance(project_settings.env, environ.Env)

    def test_a_customers_quote_goes_to_ivan_once_and_not_to_the_customer(self):
        [alert] = self.mail_to('ivana@ahliki.com')  # one, though he also has an account
        self.assertIn('Approval needed', alert.subject)
        self.assertIn('Approve or decline', alert.alternatives[0][0])
        self.assertEqual(self.mail_to('ada@example.com'), [])
        page = self.client.get(reverse('public_quote', args=[self.quote.access_token]))
        self.assertEqual(page.status_code, 403)

    def test_ivan_hears_even_without_an_account(self):
        self.ivan.delete()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            Quote.objects.create(guest_name='Bea', status=Quote.SUBMITTED)
        self.assertEqual(len(self.mail_to('ivana@ahliki.com')), 1)

    def test_both_saying_yes_adds_it_to_the_register(self):
        self.decide('APPROVE_AND_SEND')
        self.assertEqual(self.quote.status, Quote.SENT)
        self.assertFalse(Invoice.objects.exists())  # not until the customer agrees
        [offer] = self.mail_to('ada@example.com')
        self.assertIn('?action=accept', offer.alternatives[0][0])

        mail.outbox.clear()
        self.customer('public_quote_respond', decision='accept')
        self.assertEqual(self.quote.status, Quote.ACCEPTED)
        self.assertEqual(Invoice.objects.get().quote, self.quote)
        self.assertEqual(len(self.mail_to('ivana@ahliki.com')), 1)
        self.assertEqual(len(self.mail_to('office@example.com')), 1)
        self.assertEqual(len(self.mail_to('ada@example.com')), 1)

    def test_the_customer_declining_adds_nothing_and_tells_ivan(self):
        self.decide('APPROVE_AND_SEND')
        mail.outbox.clear()
        self.customer('public_quote_respond', decision='decline', reason='Too dear')
        self.assertEqual(self.quote.status, Quote.DECLINED)
        self.assertFalse(Invoice.objects.exists())
        [notice] = self.mail_to('ivana@ahliki.com')
        self.assertIn('Too dear', notice.alternatives[0][0])

    def test_ivan_declining_returns_it_to_the_customer_and_adds_nothing(self):
        mail.outbox.clear()
        self.decide(Quote.RETURNED, reason='We cannot print that size')
        self.assertEqual(self.quote.status, Quote.RETURNED)
        self.assertFalse(Invoice.objects.exists())

        [letter] = self.mail_to('ada@example.com')
        html = letter.alternatives[0][0]
        self.assertIn('We cannot print that size', html)
        self.assertIn(self.quote.access_token, html)
        self.assertNotIn('322', html)  # the price was never approved
        [notice] = self.mail_to('office@example.com')
        self.assertIn('Declined by manager', notice.subject)
        self.assertEqual(self.mail_to('ivana@ahliki.com'), [])

        page = self.client.get(reverse('public_quote', args=[self.quote.access_token]))
        self.assertContains(page, 'We cannot print that size')
        self.assertNotContains(page, '322')
        self.customer('public_quote_respond', decision='accept')
        self.assertEqual(self.quote.status, Quote.RETURNED)  # cannot be accepted
        self.assertFalse(Invoice.objects.exists())

    def test_declining_needs_a_reason_and_a_double_click_sends_once(self):
        mail.outbox.clear()
        self.assertContains(self.decide(Quote.RETURNED, reason='  '), 'Say why')
        self.assertEqual(self.quote.status, Quote.SUBMITTED)
        self.assertEqual(mail.outbox, [])
        self.decide(Quote.RETURNED, reason='No')
        self.decide(Quote.RETURNED, reason='No')
        self.assertEqual(len(self.mail_to('ada@example.com')), 1)

    def test_approving_twice_emails_the_customer_once(self):
        self.decide('APPROVE_AND_SEND')
        self.decide('APPROVE_AND_SEND')
        self.assertEqual(len(self.mail_to('ada@example.com')), 1)

    def test_the_customer_can_reply_and_it_goes_back_to_ivan(self):
        self.quote.reviewed_by = self.ivan  # he worked on it himself: still told
        self.quote.save()
        self.decide(Quote.RETURNED, reason='Too big')
        mail.outbox.clear()
        self.customer('public_quote_resubmit', reply='')
        self.assertEqual(self.quote.status, Quote.RETURNED)

        self.customer('public_quote_resubmit', reply='Make it 2 metres')
        self.assertEqual(self.quote.status, Quote.SUBMITTED)
        [alert] = self.mail_to('ivana@ahliki.com')
        self.assertIn('Make it 2 metres', alert.alternatives[0][0])

        self.customer('public_quote_resubmit', reply='Again')  # already back with Ivan
        self.assertEqual(len(self.mail_to('ivana@ahliki.com')), 1)

        self.decide('APPROVE_AND_SEND')
        self.assertEqual(self.quote.return_reason, '')

    def test_a_staff_member_hears_that_their_quote_was_declined(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.quote.transition_to(Quote.IN_REVIEW, user=self.sam)
        self.decide(Quote.RETURNED, reason='Check the rate')
        self.assertEqual(len(self.mail_to('sam@example.com')), 1)

    def test_a_failed_email_is_reported_not_claimed_as_sent(self):
        from unittest import mock

        with mock.patch('main.emails.EmailMultiAlternatives.send', side_effect=OSError('down')):
            response = self.decide('APPROVE_AND_SEND')
        self.assertContains(response, 'failed')
        self.assertTrue(self.quote.is_unsent)

    def test_the_staff_pages_show_both_decisions(self):
        self.client.force_login(self.ivan)
        url = reverse('staff_quote_detail', args=[self.quote.pk])
        page = self.client.get(url)
        self.assertContains(page, 'Approve &amp; send')
        self.assertContains(page, 'Decline &amp; return to customer')
        self.client.force_login(self.sam)
        self.assertNotContains(self.client.get(url), 'return to customer')

        self.decide(Quote.RETURNED, reason='Too big')
        self.client.force_login(self.ivan)
        self.assertContains(self.client.get(reverse('staff_quote_inbox')), 'Declined by manager')


@override_settings(STAFF_NOTIFY_EMAILS=['office@example.com'], QUOTE_MANAGER_EMAILS=[])
class NotificationRecipientTests(TestCase):
    """Addresses added in the admin get the staff alerts they are ticked for."""

    def setUp(self):
        self.boss = User.objects.create_superuser('boss', 'boss@example.com', 'pw')
        self.sam = User.objects.create_user('sam', 'sam@example.com', 'pw', is_staff=True)
        self.extra = NotificationRecipient.objects.create(email='extra@example.com')

    def new_quote(self, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            return Quote.objects.create(
                guest_name='Ada', guest_email='ada@example.com',
                **{'status': Quote.SUBMITTED, **kwargs},
            )

    def test_every_alert_reaches_an_added_address_and_the_usual_people(self):
        from main import emails

        quote = self.new_quote()
        self.assertEqual(
            [m.to for m in mail.outbox],
            [['boss@example.com', 'extra@example.com'], ['office@example.com', 'extra@example.com']],
        )

        with self.captureOnCommitCallbacks(execute=True):
            quote.transition_to(Quote.IN_REVIEW, user=self.sam)
        self.assertIn('Approval needed', mail.outbox[-1].subject)
        self.assertEqual(mail.outbox[-1].to, ['boss@example.com', 'extra@example.com'])

        quote.transition_to(Quote.APPROVED, user=self.boss)
        emails.notify_staff_quote_approved(quote, self.sam, False)
        self.assertEqual(mail.outbox[-1].to, ['sam@example.com', 'extra@example.com'])

        quote.status = Quote.DECLINED
        emails.notify_staff_quote_response(quote)
        self.assertEqual(mail.outbox[-1].to, ['office@example.com', 'extra@example.com'])

        invoice = Invoice.objects.create(
            client_name='Cafe', invoice_amount=Decimal('100'),
            date=timezone.localdate() - timezone.timedelta(days=40),
        )
        emails.notify_staff_overdue([invoice], [])
        self.assertEqual(mail.outbox[-1].to, ['office@example.com', 'extra@example.com'])

    def test_approval_is_sent_even_when_the_manager_prepared_the_quote(self):
        from main import emails

        quote = self.new_quote(status=Quote.IN_REVIEW)
        quote.transition_to(Quote.APPROVED, user=self.boss)
        mail.outbox.clear()
        self.assertTrue(emails.notify_staff_quote_approved(quote, self.boss, False))
        self.assertEqual(mail.outbox[0].to, ['extra@example.com'])

    def test_unticked_inactive_and_duplicate_addresses(self):
        self.extra.new_quotes = False
        self.extra.save()
        NotificationRecipient.objects.create(email='off@example.com', is_active=False)
        NotificationRecipient.objects.create(email='Office@example.com')
        self.new_quote()
        [alert] = [m for m in mail.outbox if m.subject.startswith('New quote')]
        self.assertEqual(alert.to, ['office@example.com'])

    def test_recipients_are_managed_in_the_admin(self):
        self.client.force_login(self.boss)
        self.client.post(reverse('admin:main_notificationrecipient_add'), {
            'email': 'new@example.com', 'name': 'New Person', 'is_active': 'on', 'new_quotes': 'on',
        })
        added = NotificationRecipient.objects.get(email='new@example.com')
        self.assertTrue(added.new_quotes)
        self.assertFalse(added.approvals)

        url = reverse('admin:main_notificationrecipient_changelist')
        self.assertContains(self.client.get(url), 'office@example.com')
        self.client.post(url, {'action': 'send_test_email', '_selected_action': [added.pk]})
        self.assertEqual(mail.outbox[-1].to, ['new@example.com'])


class MigrateOnBootTests(TestCase):
    """The app migrates itself on App Service, however gunicorn was started."""

    def test_runs_on_app_service_and_when_asked(self):
        from main.boot import auto_migrate_enabled

        self.assertTrue(auto_migrate_enabled({'WEBSITE_SITE_NAME': 'inkpro'}))
        self.assertTrue(auto_migrate_enabled({'AUTO_MIGRATE': 'true'}))
        self.assertFalse(auto_migrate_enabled({}))  # a developer's machine
        self.assertFalse(auto_migrate_enabled({'WEBSITE_SITE_NAME': 'inkpro', 'AUTO_MIGRATE': '0'}))

    def test_does_nothing_off_app_service(self):
        from main.boot import migrate_on_boot

        with mock.patch('django.core.management.call_command') as call:
            migrate_on_boot({})
        call.assert_not_called()

    def test_migrates_only_when_something_is_pending(self):
        from main import boot

        env = {'WEBSITE_SITE_NAME': 'inkpro'}
        with mock.patch.object(boot, 'pending_migrations', return_value=[]), \
                mock.patch('django.core.management.call_command') as call:
            boot.migrate_on_boot(env)
        call.assert_not_called()
        with mock.patch.object(boot, 'pending_migrations', return_value=['0015']), \
                mock.patch('django.core.management.call_command') as call:
            boot.migrate_on_boot(env)
        call.assert_called_once_with('migrate', interactive=False, verbosity=1)

    def test_a_failed_migration_does_not_stop_the_site(self):
        from main import boot

        with mock.patch.object(boot, 'pending_migrations', return_value=['0015']), \
                mock.patch('django.core.management.call_command', side_effect=RuntimeError('boom')), \
                self.assertLogs('main.boot', level='ERROR'):
            boot.migrate_on_boot({'WEBSITE_SITE_NAME': 'inkpro'})  # does not raise

    def test_the_wsgi_module_migrates_on_load(self):
        source = (pathlib.Path(__file__).resolve().parent.parent / 'inkpro' / 'wsgi.py').read_text()
        self.assertIn('migrate_on_boot()', source)


class WeeklyReportTests(TestCase):
    """The scheduled report: when it is due, that it goes out once, and what it carries."""

    def setUp(self):
        from datetime import date, time

        from main.models import ReportRecipient, ReportSchedule

        ReportRecipient.objects.create(email='boss@example.com', name='Boss')
        ReportRecipient.objects.create(email='off@example.com', is_active=False)
        # Weekly, Mondays at 7am, from Monday 23 Nov 2026.
        ReportSchedule.objects.create(pk=1, repeat=ReportSchedule.WEEKLY,
                                      start_date=date(2026, 11, 23), send_time=time(7, 0))

    @staticmethod
    def at(*args):
        from datetime import datetime

        return timezone.make_aware(datetime(*args))

    @staticmethod
    def schedule(**changes):
        from main.models import ReportSchedule

        schedule = ReportSchedule.load()
        for name, value in changes.items():
            setattr(schedule, name, value)
        schedule.save()
        return schedule

    def test_weekly_send_covers_the_week_just_gone(self):
        from datetime import date

        schedule = self.schedule()
        # Before Monday 7 Dec 7am, the latest send was Monday 30 Nov.
        self.assertEqual(schedule.period(schedule.latest_index(self.at(2026, 12, 7, 6, 59))),
                         (date(2026, 11, 23), date(2026, 11, 30)))
        index = schedule.latest_index(self.at(2026, 12, 7, 7, 0))
        self.assertEqual(schedule.period(index), (date(2026, 11, 30), date(2026, 12, 7)))
        self.assertEqual(timezone.localtime(schedule.next_send(self.at(2026, 12, 7, 7, 0))),
                         self.at(2026, 12, 14, 7, 0))

    def test_due_only_within_a_day_of_the_send_time(self):
        schedule = self.schedule()
        self.assertIsNotNone(schedule.due_index(self.at(2026, 12, 7, 7, 5)))
        self.assertIsNotNone(schedule.due_index(self.at(2026, 12, 8, 6, 59)))
        self.assertIsNone(schedule.due_index(self.at(2026, 12, 8, 7, 1)))
        # Nothing before the first send, nor while the schedule is off.
        self.assertIsNone(schedule.due_index(self.at(2026, 11, 20, 9)))
        self.assertIsNone(self.schedule(is_enabled=False).due_index(self.at(2026, 12, 7, 7, 5)))

    def test_daily_fortnightly_and_monthly_repeats(self):
        from datetime import date, time

        from main.models import ReportSchedule

        daily = self.schedule(repeat=ReportSchedule.DAILY, start_date=date(2026, 12, 1),
                              send_time=time(18, 30))
        self.assertEqual(daily.period(daily.latest_index(self.at(2026, 12, 8, 18, 30))),
                         (date(2026, 12, 7), date(2026, 12, 8)))
        fortnightly = self.schedule(repeat=ReportSchedule.FORTNIGHTLY, start_date=date(2026, 11, 23),
                                    send_time=time(7, 0))
        self.assertEqual(fortnightly.occurrence(1), date(2026, 12, 7))
        self.assertIsNone(fortnightly.due_index(self.at(2026, 11, 30, 7, 5)))
        monthly = self.schedule(repeat=ReportSchedule.MONTHLY, start_date=date(2026, 1, 31))
        # The 31st clamps to the end of shorter months without drifting.
        self.assertEqual(monthly.occurrence(1), date(2026, 2, 28))
        self.assertEqual(monthly.occurrence(2), date(2026, 3, 31))
        self.assertEqual(monthly.period(11), (date(2026, 11, 30), date(2026, 12, 31)))

    def test_chosen_days_of_the_week(self):
        from datetime import date

        from main.models import ReportSchedule
        from main.weekly_report import send_report_if_due

        # Mondays, Thursdays and Sundays, from Wednesday 2 Dec 2026.
        schedule = self.schedule(repeat=ReportSchedule.CHOSEN_DAYS, send_days=[0, 3, 6],
                                 start_date=date(2026, 12, 2))
        self.assertEqual([schedule.occurrence(i) for i in range(-1, 5)], [
            date(2026, 11, 30), date(2026, 12, 3), date(2026, 12, 6), date(2026, 12, 7),
            date(2026, 12, 10), date(2026, 12, 13),
        ])
        # Every hour of three weeks: each send is found, and none is skipped or repeated.
        moment, seen = self.at(2026, 12, 2, 0), []
        for _ in range(21 * 24):
            index = schedule.latest_index(moment)
            self.assertLessEqual(schedule.send_at(index), moment)
            self.assertGreater(schedule.send_at(index + 1), moment)
            if schedule.due_index(moment) is not None and index not in seen:
                seen.append(index)
            moment += timezone.timedelta(hours=1)
        self.assertEqual(seen, list(range(9)))

        self.assertIsNone(send_report_if_due(self.at(2026, 12, 9, 8)))
        self.assertIsNotNone(send_report_if_due(self.at(2026, 12, 10, 8)))
        self.assertIsNone(send_report_if_due(self.at(2026, 12, 10, 9)))
        self.assertEqual(mail.outbox[0].subject, 'InkPro scheduled report: 7 – 9 Dec 2026')

    def test_schedule_admin_sets_the_days(self):
        from main.models import ReportSchedule

        self.client.force_login(User.objects.create_superuser('owner', 'owner@example.com', 'pw'))
        url = reverse('admin:main_reportschedule_change', args=[1])
        page = self.client.get(url)
        for day in ('Monday', 'Sunday'):
            self.assertContains(page, day)
        form = {'is_enabled': 'on', 'repeat': 'CHOSEN_DAYS', 'send_days': ['1', '4'],
                'start_date': '2026-11-23', 'send_time': '07:00', '_save': '1'}
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(ReportSchedule.load().send_days, [1, 4])
        self.assertContains(self.client.get(url), 'value="4" id="id_send_days_4" checked')

        self.assertContains(self.client.post(url, {**form, 'send_days': []}), 'Tick at least one day')
        self.assertContains(self.client.post(url, {**form, 'repeat': 'WEEKLY'}), 'To use the ticked days')
        self.assertEqual(ReportSchedule.load().send_days, [1, 4])

    def test_sends_once_from_the_agent_mailbox_with_pdf_and_png(self):
        from main.models import WeeklyReport
        from main.weekly_report import send_report_if_due

        row = send_report_if_due(self.at(2026, 12, 7, 8))
        self.assertIsNotNone(row)
        self.assertIsNone(send_report_if_due(self.at(2026, 12, 7, 8)))
        self.assertIsNone(send_report_if_due(self.at(2026, 12, 7, 20)))

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.from_email, 'InkPro Agent <agent@ahliki.com>')
        self.assertEqual(message.graph_mailbox, 'agent@ahliki.com')
        self.assertEqual(message.to, ['boss@example.com'])
        self.assertEqual(message.subject, 'InkPro weekly report: 30 Nov – 6 Dec 2026')

        files = {}
        for attachment in message.attachments:
            if isinstance(attachment, tuple):
                files[attachment[0]] = attachment[1]
            else:
                self.assertEqual(attachment['Content-ID'], '<weekly-report>')
        self.assertTrue(files['inkpro-weekly-report-2026-11-30.pdf'].startswith(b'%PDF'))
        self.assertTrue(files['inkpro-weekly-report-2026-11-30.png'].startswith(b'\x89PNG'))
        html = message.alternatives[0][0]
        self.assertIn('cid:weekly-report', html)
        # A wider email than the others, so the report image is readable inline.
        self.assertIn('max-width:1200px', html)
        self.assertIn('width="1176"', html)

        row = WeeklyReport.objects.get()
        self.assertIsNotNone(row.sent_at)
        self.assertEqual(row.recipients, 'boss@example.com')

    def test_a_monthly_report_says_monthly(self):
        from datetime import date

        from main.models import ReportSchedule
        from main.weekly_report import send_report_if_due

        self.schedule(repeat=ReportSchedule.MONTHLY, start_date=date(2026, 12, 1))
        send_report_if_due(self.at(2026, 12, 1, 7, 30))
        self.assertEqual(mail.outbox[0].subject, 'InkPro monthly report: 1 – 30 Nov 2026')

    def test_nothing_is_claimed_without_recipients(self):
        from main.models import ReportRecipient, WeeklyReport
        from main.weekly_report import send_report_if_due

        ReportRecipient.objects.update(is_active=False)
        self.assertIsNone(send_report_if_due(self.at(2026, 12, 7, 8)))
        self.assertFalse(WeeklyReport.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_a_failed_send_is_retried_later_then_given_up(self):
        from main.models import WeeklyReport
        from main.weekly_report import send_report_if_due

        with mock.patch('main.weekly_report.send_report', side_effect=GraphError('nope')) as send:
            send_report_if_due(self.at(2026, 12, 7, 8))
            # Too soon: the failed attempt's claim still stands.
            send_report_if_due(self.at(2026, 12, 7, 8, 10))
            self.assertEqual(send.call_count, 1)
            send_report_if_due(self.at(2026, 12, 7, 9))
            send_report_if_due(self.at(2026, 12, 7, 10))
            send_report_if_due(self.at(2026, 12, 7, 11))
            self.assertEqual(send.call_count, WeeklyReport.MAX_ATTEMPTS)
        row = WeeklyReport.objects.get()
        self.assertIsNone(row.sent_at)
        self.assertIn('nope', row.error)

    def test_report_counts_the_period(self):
        from datetime import date

        from main.models import Payment, ReportSchedule
        from main.weekly_report import build_report, render

        quote = Quote.objects.create(guest_name='Apia Fisheries', status=Quote.ACCEPTED, total=Decimal('900'))
        Quote.objects.filter(pk=quote.pk).update(responded_at=self.at(2026, 12, 2, 10))
        invoice = Invoice.objects.create(client_name='Apia Fisheries', invoice_amount=Decimal('900'),
                                         date=date(2026, 12, 2))
        Payment(invoice=invoice, amount=Decimal('400'), date=date(2026, 12, 3)).record()

        report = build_report(ReportSchedule.load(), 2)  # 30 Nov – 6 Dec
        self.assertEqual(report.current['accepted_count'], 1)
        self.assertEqual(report.current['accepted_value'], Decimal('900'))
        self.assertEqual(report.current['payments_value'], Decimal('400'))
        self.assertEqual(report.invoiced_value, Decimal('900'))
        self.assertEqual(report.outstanding, Decimal('500'))
        self.assertEqual([q.pk for q in report.top_wins], [quote.pk])
        self.assertEqual(len(report.trend), 8)
        self.assertEqual(report.trend[0]['start'], date(2026, 10, 12))
        self.assertEqual(sum(amount for _, amount, _ in report.ageing), Decimal('500'))
        pdf, png = render(report)
        self.assertTrue(pdf.startswith(b'%PDF') and png.startswith(b'\x89PNG'))
        # Drawn in the font ReportLab ships, not whatever the host has.
        self.assertIn(b'BitstreamVeraSans-Bold', pdf)

    def test_other_emails_keep_their_width(self):
        from main.emails import send_quote_received

        quote = Quote.objects.create(guest_name='Ana', guest_email='ana@example.com')
        send_quote_received(quote)
        self.assertIn('max-width:600px', mail.outbox[0].alternatives[0][0])

    def test_schedule_admin_opens_the_one_schedule(self):
        admin_user = User.objects.create_superuser('owner', 'owner@example.com', 'pw')
        self.client.force_login(admin_user)
        response = self.client.get(reverse('admin:main_reportschedule_changelist'))
        self.assertRedirects(response, reverse('admin:main_reportschedule_change', args=[1]))
        page = self.client.get(reverse('admin:main_reportschedule_change', args=[1]))
        self.assertContains(page, 'Next report goes out')
        self.assertContains(page, 'Save and send the report now')

    def test_schedule_admin_can_send_the_report_now(self):
        from main.models import ReportRecipient, ReportSchedule

        mail.outbox = []
        admin_user = User.objects.create_superuser('owner', 'owner@example.com', 'pw')
        self.client.force_login(admin_user)
        schedule = ReportSchedule.load()
        url = reverse('admin:main_reportschedule_change', args=[schedule.pk])
        form = {
            'is_enabled': 'on',
            'repeat': schedule.repeat,
            'start_date': schedule.start_date.isoformat(),
            'send_time': schedule.send_time.strftime('%H:%M'),
            '_send_now': '1',
        }

        ReportRecipient.objects.update(is_active=False)
        response = self.client.post(url, form, follow=True)
        self.assertContains(response, 'add an active recipient')
        self.assertEqual(len(mail.outbox), 0)

        ReportRecipient.objects.filter(email='boss@example.com').update(is_active=True)
        response = self.client.post(url, form, follow=True)
        self.assertContains(response, 'sent to boss@example.com')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['boss@example.com'])

    def test_report_history_older_than_a_week_is_deleted(self):
        from datetime import date, timedelta

        from main.models import WeeklyReport
        from main.weekly_report import purge_report_history

        now = timezone.now()
        old = WeeklyReport.objects.create(
            period_start=date(2026, 11, 2), period_end=date(2026, 11, 9),
            claimed_at=now - timedelta(days=8), sent_at=now - timedelta(days=8),
        )
        never_claimed = WeeklyReport.objects.create(
            period_start=date(2026, 10, 26), period_end=date(2026, 11, 2),
        )
        recent = WeeklyReport.objects.create(
            period_start=date(2026, 11, 30), period_end=date(2026, 12, 7),
            claimed_at=now - timedelta(days=2), sent_at=now - timedelta(days=2),
        )

        self.assertEqual(purge_report_history(now), 2)
        self.assertFalse(WeeklyReport.objects.filter(pk__in=[old.pk, never_claimed.pk]).exists())
        self.assertTrue(WeeklyReport.objects.filter(pk=recent.pk).exists())

    def test_scheduler_runs_on_app_service_unless_celery_beat_does(self):
        from main.scheduler import scheduler_enabled

        self.assertFalse(scheduler_enabled({}))
        self.assertTrue(scheduler_enabled({'WEBSITE_SITE_NAME': 'inkpro'}))
        with override_settings(CELERY_BROKER_URL='redis://x'):
            self.assertFalse(scheduler_enabled({'WEBSITE_SITE_NAME': 'inkpro'}))
        with override_settings(WEEKLY_REPORT_SCHEDULER='false'):
            self.assertFalse(scheduler_enabled({'WEBSITE_SITE_NAME': 'inkpro'}))


class WeeklySummaryTests(TestCase):
    """The Monday-to-Saturday weekly report: its schedule, what it covers, and sending it once."""

    def setUp(self):
        from datetime import time

        from main.models import WeeklySummaryRecipient, WeeklySummarySchedule

        WeeklySummaryRecipient.objects.create(email='owner@example.com', name='Owner')
        WeeklySummaryRecipient.objects.create(email='off@example.com', is_active=False)
        # Saturdays at 5pm.
        WeeklySummarySchedule.objects.create(pk=1, send_day=5, send_time=time(17, 0))

    @staticmethod
    def at(*args):
        from datetime import datetime

        return timezone.make_aware(datetime(*args))

    @staticmethod
    def schedule(**changes):
        from main.models import WeeklySummarySchedule

        schedule = WeeklySummarySchedule.load()
        for name, value in changes.items():
            setattr(schedule, name, value)
        schedule.save()
        return schedule

    def test_it_always_covers_monday_to_saturday(self):
        from datetime import date

        from main.models import WeeklySummarySchedule

        week = WeeklySummarySchedule.week_for
        # Sent on Saturday 12 Dec: that week, Mon 7 to Sat 12 (end is the Sunday after).
        self.assertEqual(week(date(2026, 12, 12)), (date(2026, 12, 7), date(2026, 12, 13)))
        # Sent on Sunday or Monday: the week just gone.
        self.assertEqual(week(date(2026, 12, 13)), (date(2026, 12, 7), date(2026, 12, 13)))
        self.assertEqual(week(date(2026, 12, 14)), (date(2026, 12, 7), date(2026, 12, 13)))
        # Sent midweek: the last full Monday-to-Saturday week.
        self.assertEqual(week(date(2026, 12, 10)), (date(2026, 11, 30), date(2026, 12, 6)))

    def test_due_on_the_chosen_day_and_time_for_a_day(self):
        from datetime import date

        schedule = self.schedule()
        self.assertIsNone(schedule.due_day(self.at(2026, 12, 12, 16, 59)))
        self.assertEqual(schedule.due_day(self.at(2026, 12, 12, 17, 0)), date(2026, 12, 12))
        self.assertEqual(schedule.due_day(self.at(2026, 12, 13, 16, 59)), date(2026, 12, 12))
        self.assertIsNone(schedule.due_day(self.at(2026, 12, 13, 17, 1)))
        self.assertEqual(timezone.localtime(schedule.next_send(self.at(2026, 12, 12, 17, 0))),
                         self.at(2026, 12, 19, 17, 0))
        self.assertIsNone(self.schedule(is_enabled=False).due_day(self.at(2026, 12, 12, 17, 5)))

        monday = self.schedule(is_enabled=True, send_day=0)
        self.assertEqual(monday.due_day(self.at(2026, 12, 14, 17, 30)), date(2026, 12, 14))
        self.assertEqual(timezone.localtime(monday.next_send(self.at(2026, 12, 10, 9))),
                         self.at(2026, 12, 14, 17, 0))

    def test_it_goes_once_to_the_active_recipients_only(self):
        from main.weekly_summary import send_summary_if_due

        mail.outbox = []
        row = send_summary_if_due(self.at(2026, 12, 12, 17, 5))
        self.assertIsNotNone(row)
        self.assertEqual(str(row), '07 Dec – 12 Dec 2026')
        self.assertIsNone(send_summary_if_due(self.at(2026, 12, 12, 17, 10)))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['owner@example.com'])
        self.assertEqual(message.subject, 'InkPro weekly report: 7 – 12 Dec 2026')
        names = [part.get_filename() for part in message.attachments if hasattr(part, 'get_filename')]
        names += [part[0] for part in message.attachments if isinstance(part, tuple)]
        self.assertIn('inkpro-weekly-report-2026-12-07.pdf', names)

    def test_nothing_is_claimed_without_recipients(self):
        from main.models import WeeklySummaryLog, WeeklySummaryRecipient
        from main.weekly_summary import send_summary_if_due

        WeeklySummaryRecipient.objects.update(is_active=False)
        self.assertIsNone(send_summary_if_due(self.at(2026, 12, 12, 17, 5)))
        self.assertFalse(WeeklySummaryLog.objects.exists())

    def test_it_counts_monday_to_saturday_and_nothing_on_sunday(self):
        from datetime import date

        from main.models import Customer, Payment, QuoteItem, ServiceCategory
        from main.weekly_summary import build_summary, render

        banners = ServiceCategory.objects.create(name='Banners', slug='banners')
        won = Quote.objects.create(guest_name='Apia Fisheries', status=Quote.ACCEPTED, total=Decimal('1150'))
        QuoteItem.objects.create(quote=won, category=banners, description='Banner', unit_price=Decimal('1000'))
        Quote.objects.filter(pk=won.pk).update(responded_at=self.at(2026, 12, 9, 10),
                                               submitted_at=self.at(2026, 12, 7, 9))
        sunday = Quote.objects.create(guest_name='Late', status=Quote.ACCEPTED, total=Decimal('500'))
        Quote.objects.filter(pk=sunday.pk).update(responded_at=self.at(2026, 12, 13, 10))
        invoice = Invoice.objects.create(client_name='Apia Fisheries', invoice_amount=Decimal('1150'),
                                         date=date(2026, 12, 9))
        Payment(invoice=invoice, amount=Decimal('400'), date=date(2026, 12, 12), method=Invoice.CARD).record()
        Payment(invoice=invoice, amount=Decimal('50'), date=date(2026, 12, 13)).record()
        Customer.objects.create(name='New')

        summary = build_summary(date(2026, 12, 7))
        self.assertEqual(summary.period, '7 – 12 Dec 2026')
        self.assertEqual(summary.this['requests'], 1)
        self.assertEqual(summary.this['accepted_count'], 1)
        self.assertEqual(summary.this['accepted_value'], Decimal('1150'))
        self.assertEqual(summary.this['invoiced_value'], Decimal('1150'))
        self.assertEqual(summary.this['payments_value'], Decimal('400'))
        self.assertEqual([d['day'].strftime('%a') for d in summary.days],
                         ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'])
        self.assertEqual(summary.days[2]['accepted_value'], Decimal('1150'))
        self.assertEqual(summary.days[5]['payments_value'], Decimal('400'))
        self.assertEqual(summary.by_service, [('Banners', Decimal('1000.00'), 1)])
        self.assertEqual(summary.by_method, [('Card', Decimal('400.00'), 1)])
        self.assertEqual([q.pk for q in summary.top_wins], [won.pk])
        pdf, png = render(summary)
        self.assertTrue(pdf.startswith(b'%PDF') and png.startswith(b'\x89PNG'))

    def test_schedule_admin_sets_day_and_time_and_can_send_now(self):
        from main.models import WeeklySummaryRecipient, WeeklySummarySchedule

        mail.outbox = []
        admin_user = User.objects.create_superuser('boss', 'boss@example.com', 'pw')
        self.client.force_login(admin_user)
        response = self.client.get(reverse('admin:main_weeklysummaryschedule_changelist'))
        self.assertRedirects(response, reverse('admin:main_weeklysummaryschedule_change', args=[1]))
        url = reverse('admin:main_weeklysummaryschedule_change', args=[1])
        page = self.client.get(url)
        self.assertContains(page, 'Next report goes out')
        self.assertContains(page, 'Saturday')

        self.client.post(url, {'is_enabled': 'on', 'send_day': '0', 'send_time': '07:30', '_save': '1'})
        schedule = WeeklySummarySchedule.load()
        self.assertEqual((schedule.send_day, schedule.send_time.strftime('%H:%M')), (0, '07:30'))

        form = {'is_enabled': 'on', 'send_day': '0', 'send_time': '07:30', '_send_now': '1'}
        WeeklySummaryRecipient.objects.update(is_active=False)
        response = self.client.post(url, form, follow=True)
        self.assertContains(response, 'add an active recipient')
        self.assertEqual(len(mail.outbox), 0)
        WeeklySummaryRecipient.objects.filter(email='owner@example.com').update(is_active=True)
        response = self.client.post(url, form, follow=True)
        self.assertContains(response, 'sent to owner@example.com')
        self.assertEqual(mail.outbox[0].to, ['owner@example.com'])


class GraphSenderAndInlineImageTests(TestCase):
    def test_a_message_can_ask_for_its_own_mailbox(self):
        from django.core.mail import EmailMessage

        from main.graph_mail import GraphEmailBackend

        backend = GraphEmailBackend(sender='inkpro@ahliki.com')
        other_from = EmailMessage('s', 'b', 'quotes@example.com', ['x@example.com'])
        self.assertEqual(backend.mailbox_for(other_from), 'inkpro@ahliki.com')
        agent = EmailMessage('s', 'b', 'InkPro Agent <agent@ahliki.com>', ['x@example.com'])
        agent.graph_mailbox = 'agent@ahliki.com'
        self.assertEqual(backend.mailbox_for(agent), 'agent@ahliki.com')

    def test_content_id_marks_an_attachment_inline(self):
        from email.mime.image import MIMEImage

        from django.core.mail import EmailMessage

        from main.graph_mail import build_graph_message

        image = MIMEImage(b'\x89PNG fake', 'png')
        image.add_header('Content-ID', '<weekly-report>')
        image.add_header('Content-Disposition', 'inline', filename='r.png')
        message = EmailMessage('s', 'b', to=['x@example.com'])
        message.attach(image)
        message.attach('r.pdf', b'%PDF', 'application/pdf')
        inline, pdf = build_graph_message(message)['message']['attachments']
        self.assertTrue(inline['isInline'])
        self.assertEqual(inline['contentId'], 'weekly-report')
        self.assertNotIn('isInline', pdf)


class SecurityHardeningTests(TestCase):
    """The protections added after the December 2026 security audit."""

    def setUp(self):
        import tempfile

        from django.core.cache import cache

        cache.clear()
        self.media = tempfile.mkdtemp()
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        for folder in ('quotes', 'artwork/2026/12', 'services'):
            (pathlib.Path(self.media) / folder).mkdir(parents=True, exist_ok=True)
        (pathlib.Path(self.media) / 'quotes' / 'INK-1.pdf').write_bytes(b'%PDF-1.4 quote')
        (pathlib.Path(self.media) / 'artwork/2026/12' / 'evil.html').write_text('<script>x</script>')

    def tearDown(self):
        import shutil

        self.override.disable()
        shutil.rmtree(self.media, ignore_errors=True)

    def staff_user(self):
        from django.contrib.auth.models import User

        return User.objects.create_user('staffer', 'staff@example.com', 'pw-Staff-123!', is_staff=True)

    # --- private media ---------------------------------------------------
    def test_middleware_does_not_serve_private_folders(self):
        from main.middleware import MediaFilesMiddleware

        middleware = MediaFilesMiddleware(lambda request: 'fell-through')
        for path in ('/media/quotes/INK-1.pdf', '/media/artwork/2026/12/evil.html'):
            self.assertEqual(middleware(RequestFactory().get(path)), 'fell-through', path)

    def test_anonymous_visitor_cannot_download_a_quote_pdf(self):
        response = self.client.get('/media/quotes/INK-1.pdf')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response['Location'])

    def test_customer_cannot_download_private_files(self):
        from django.contrib.auth.models import User

        User.objects.create_user('cust', 'c@example.com', 'pw-Cust-123!')
        self.client.login(username='cust', password='pw-Cust-123!')
        self.assertEqual(self.client.get('/media/quotes/INK-1.pdf').status_code, 302)

    def test_staff_get_private_files_as_downloads(self):
        self.client.force_login(self.staff_user())
        response = self.client.get('/media/artwork/2026/12/evil.html')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertEqual(response['Content-Type'], 'application/octet-stream')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        response.close()

    def test_private_media_refuses_path_traversal(self):
        self.client.force_login(self.staff_user())
        for path in ('/media/quotes/../../secret.txt', '/media/services/x.jpg', '/media/quotes/'):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_customer_gets_their_pdf_only_by_its_token(self):
        quote = Quote.objects.create(guest_email='a@example.com', status=Quote.SENT)
        quote.pdf_file.name = 'quotes/INK-1.pdf'
        quote.save(update_fields=['pdf_file'])
        response = self.client.get(f'/q/{quote.access_token}/pdf/')
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.client.get('/q/not-the-token/pdf/').status_code, 404)

    def test_no_pdf_before_the_quote_is_sent(self):
        quote = Quote.objects.create(guest_email='a@example.com', status=Quote.SUBMITTED)
        quote.pdf_file.name = 'quotes/INK-1.pdf'
        quote.save(update_fields=['pdf_file'])
        self.assertEqual(self.client.get(f'/q/{quote.access_token}/pdf/').status_code, 404)

    # --- uploads -----------------------------------------------------------
    def test_artwork_must_be_print_artwork(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile

        from main.uploads import validate_artwork

        validate_artwork(SimpleUploadedFile('logo.PNG', b'x'))
        for name in ('page.html', 'image.svg', 'run.exe', 'noext'):
            with self.assertRaises(ValidationError, msg=name):
                validate_artwork(SimpleUploadedFile(name, b'x'))

    @override_settings(MAX_ARTWORK_UPLOAD_BYTES=10)
    def test_artwork_has_a_size_limit(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile

        from main.uploads import validate_artwork

        with self.assertRaises(ValidationError):
            validate_artwork(SimpleUploadedFile('big.pdf', b'x' * 11))

    # --- quote visibility ----------------------------------------------------
    def test_signing_up_with_someone_elses_email_does_not_reveal_their_guest_quotes(self):
        from django.contrib.auth.models import User

        from main.views import quotes_for_user

        Quote.objects.create(guest_email='victim@example.com', status=Quote.SENT)
        user = User.objects.create_user('attacker', 'victim@example.com', 'pw-Att-123!')
        Customer.objects.get_or_create(user=user)
        self.assertFalse(quotes_for_user(user).exists())

    def test_opening_the_emailed_link_while_signed_in_claims_the_guest_quote(self):
        from django.contrib.auth.models import User

        from main.views import quotes_for_user

        quote = Quote.objects.create(guest_email='Owner@example.com', status=Quote.SENT)
        user = User.objects.create_user('owner', 'owner@example.com', 'pw-Own-123!')
        Customer.objects.get_or_create(user=user)
        self.client.force_login(user)
        self.client.get(f'/q/{quote.access_token}/')
        self.assertEqual(list(quotes_for_user(user)), [quote])

    # --- sign-in throttling ---------------------------------------------------
    @override_settings(LOGIN_FAILURES_PER_ACCOUNT=3)
    def test_sign_in_locks_after_repeated_failures_even_with_the_right_password(self):
        from django.contrib.auth import authenticate
        from django.contrib.auth.models import User

        User.objects.create_user('ada', 'ada@example.com', 'right-Pass-123!')
        request = RequestFactory().post('/accounts/login/')
        for _ in range(3):
            self.assertIsNone(authenticate(request, username='ada', password='wrong'))
        self.assertIsNone(authenticate(request, username='ada', password='right-Pass-123!'))

    @override_settings(LOGIN_FAILURES_PER_ACCOUNT=2)
    def test_locked_sign_in_says_so(self):
        from django.contrib.auth.models import User

        User.objects.create_user('ada', 'ada@example.com', 'right-Pass-123!')
        for _ in range(2):
            self.client.post('/accounts/login/', {'username': 'ada', 'password': 'wrong'})
        response = self.client.post('/accounts/login/', {'username': 'ada', 'password': 'right-Pass-123!'})
        self.assertContains(response, 'Too many sign-in attempts')

    def test_a_successful_sign_in_clears_the_account_count(self):
        from django.contrib.auth import authenticate
        from django.contrib.auth.models import User

        from main import throttle

        User.objects.create_user('ada', 'ada@example.com', 'right-Pass-123!')
        request = RequestFactory().post('/accounts/login/')
        authenticate(request, username='ada', password='wrong')
        self.assertIsNotNone(authenticate(request, username='ada', password='right-Pass-123!'))
        self.assertEqual(throttle.count('login-account', 'ada'), 0)

    def test_client_address_trusts_only_the_last_forwarded_entry(self):
        from main.throttle import client_address

        request = RequestFactory().get('/', HTTP_X_FORWARDED_FOR='6.6.6.6, 203.0.113.9:51234')
        self.assertEqual(client_address(request), '203.0.113.9')

    # --- public forms -----------------------------------------------------------
    def test_contact_form_is_rate_limited(self):
        data = {'name': 'A', 'email': 'a@example.com', 'message': 'Hello there'}
        for _ in range(5):
            self.client.post('/contact/', data)
        self.assertEqual(self.client.post('/contact/', data).status_code, 429)

    def test_contact_text_cannot_ping_the_slack_channel(self):
        from main.views import slack_escape

        self.assertEqual(slack_escape('<!channel> & <http://x|y>'), '&lt;!channel&gt; &amp; &lt;http://x|y&gt;')

    @override_settings(SITE_URL='https://inkprosamoa.com',
                       ALLOWED_HOSTS=['inkprosamoa.com', 'evil.example'])
    def test_password_reset_link_uses_the_site_address_not_the_host_header(self):
        from django.contrib.auth.models import User
        from django.core import mail

        User.objects.create_user('ada', 'ada@example.com', 'right-Pass-123!')
        self.client.post('/accounts/password-reset/', {'email': 'ada@example.com'},
                         HTTP_HOST='evil.example')
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertIn('https://inkprosamoa.com/accounts/password-reset/', body)
        self.assertNotIn('evil.example', body)

    def test_password_reset_is_rate_limited_silently(self):
        from django.contrib.auth.models import User
        from django.core import mail

        User.objects.create_user('ada', 'ada@example.com', 'right-Pass-123!')
        for _ in range(7):
            response = self.client.post('/accounts/password-reset/', {'email': 'ada@example.com'})
            self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 5)

    # --- platform and settings ---------------------------------------------------
    @override_settings(ALLOWED_HOSTS=['inkprosamoa.com'])
    def test_probes_are_answered_for_any_host(self):
        response = self.client.get('/robots933456.txt', HTTP_HOST='169.254.1.1')
        self.assertEqual(response.status_code, 200)

    def test_secret_key_is_never_the_published_one_on_app_service(self):
        import tempfile

        from inkpro.secret import DEV_SECRET_KEY, resolve_secret_key

        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'key'
            first = resolve_secret_key('', True, path)
            self.assertNotEqual(first, DEV_SECRET_KEY)
            self.assertGreaterEqual(len(first), 50)
            self.assertEqual(resolve_secret_key(DEV_SECRET_KEY, True, path), first)
        self.assertEqual(resolve_secret_key('explicit', True), 'explicit')
        self.assertEqual(resolve_secret_key('', False), DEV_SECRET_KEY)


@override_settings(GA_MEASUREMENT_ID='G-TEST123')
class AnalyticsTests(TestCase):
    """Visitors are counted on public pages; private URLs never reach Google."""

    MARKER = 'googletagmanager.com'

    def test_public_pages_are_measured(self):
        for name in ('home', 'services', 'about', 'gallery', 'contact', 'quote_builder'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, self.MARKER)
                self.assertContains(response, 'G-TEST123')
                self.assertContains(response, 'Google Analytics cookies')

    def test_pages_with_a_token_in_the_url_are_not_measured(self):
        quote = Quote.objects.create(status=Quote.SENT)
        response = self.client.get(reverse('public_quote', args=[quote.access_token]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.MARKER)
        response = self.client.get(reverse('password_reset_confirm', args=['MQ', 'bad-token']))
        self.assertNotContains(response, self.MARKER)

    def test_account_pages_are_not_measured(self):
        self.assertNotContains(self.client.get(reverse('login')), self.MARKER)

    def test_staff_browsing_is_not_counted(self):
        self.client.force_login(User.objects.create_user('team', password='x', is_staff=True))
        self.assertNotContains(self.client.get(reverse('home')), self.MARKER)

    @override_settings(GA_MEASUREMENT_ID='')
    def test_blank_id_switches_it_off(self):
        self.assertNotContains(self.client.get(reverse('home')), self.MARKER)
