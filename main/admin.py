"""Django admin — the owner's control surface for pricing, roles and email copy."""

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.core.mail import send_mail
from django.urls import reverse
from django.utils.html import format_html

from .models import (
    CategoryImage,
    Customer,
    EmailTemplate,
    Invoice,
    NotificationRecipient,
    PricingRule,
    Quote,
    QuoteItem,
    ReportRecipient,
    ReportSchedule,
    ServiceCategory,
    UrgentFee,
    WeeklyReport,
    WeeklySummaryLog,
    WeeklySummaryRecipient,
    WeeklySummarySchedule,
)


class CategoryImageInline(admin.TabularInline):
    model = CategoryImage
    extra = 0
    fields = ('preview', 'image', 'caption', 'alt_text', 'is_hero', 'display_order')
    readonly_fields = ('preview',)

    @admin.display(description='Preview')
    def preview(self, obj):
        if not obj.image:
            return '—'
        return format_html(
            '<img src="{}" style="height:56px;border-radius:4px;">', obj.image.url
        )


class PricingRuleInline(admin.TabularInline):
    model = PricingRule
    extra = 0
    fields = (
        'name',
        'pricing_type',
        'base_price',
        'min_price',
        'max_price',
        'unit_label',
        'min_qty',
        'gst_inclusive',
        'display_order',
        'is_active',
    )


@admin.register(ServiceCategory)
class ServiceCategoryAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'slug', 'rule_count', 'photo_count', 'display_order', 'is_active', 'show_in_hero'
    )
    list_editable = ('display_order', 'is_active', 'show_in_hero')
    list_filter = ('is_active', 'show_in_hero')
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ('name', 'description')
    inlines = [CategoryImageInline, PricingRuleInline]
    actions = ['show_in_hero_action', 'hide_from_hero_action']

    @admin.action(description='Show the selected services in the homepage hero')
    def show_in_hero_action(self, request, queryset):
        count = queryset.update(show_in_hero=True)
        self.message_user(request, f'{count} service(s) will show in the homepage hero.')

    @admin.action(description='Hide the selected services from the homepage hero')
    def hide_from_hero_action(self, request, queryset):
        count = queryset.update(show_in_hero=False)
        self.message_user(request, f'{count} service(s) hidden from the homepage hero.')

    @admin.display(description='Pricing rules')
    def rule_count(self, obj):
        return obj.pricing_rules.count()

    @admin.display(description='Photos')
    def photo_count(self, obj):
        return obj.images.count()


@admin.register(PricingRule)
class PricingRuleAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'category',
        'pricing_type',
        'base_price',
        'price_range_label',
        'unit_label',
        'min_qty',
        'is_active',
    )
    list_filter = ('category', 'pricing_type', 'is_active', 'gst_inclusive')
    search_fields = ('name', 'category__name', 'notes')
    list_editable = ('base_price', 'is_active')


@admin.register(UrgentFee)
class UrgentFeeAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'description', 'is_active')


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'contact_email', 'phone', 'customer_type', 'created_at')
    list_filter = ('customer_type',)
    search_fields = ('company_name', 'name', 'email', 'phone', 'user__username')
    raw_id_fields = ('user',)


class QuoteItemInline(admin.TabularInline):
    model = QuoteItem
    extra = 0
    fields = ('description', 'category', 'size', 'quantity', 'unit_price', 'line_total', 'added_by_staff')
    readonly_fields = ('line_total',)


@admin.register(Quote)
class QuoteAdmin(admin.ModelAdmin):
    list_display = (
        'quote_number',
        'contact_name',
        'status',
        'total',
        'is_urgent',
        'created_at',
        'review_link',
    )
    list_filter = ('status', 'is_urgent', 'created_at')
    search_fields = ('quote_number', 'guest_name', 'guest_email', 'customer__company_name')
    readonly_fields = (
        'quote_number',
        'access_token',
        'subtotal',
        'gst_amount',
        'total',
        'created_at',
        'updated_at',
        'submitted_at',
        'reviewed_at',
        'sent_at',
        'responded_at',
        'public_link',
    )
    inlines = [QuoteItemInline]
    date_hierarchy = 'created_at'

    @admin.display(description='Review')
    def review_link(self, obj):
        if not obj.pk:
            return '—'
        return format_html(
            '<a href="{}">Open in staff portal</a>', reverse('staff_quote_detail', args=[obj.pk])
        )

    @admin.display(description='Customer link')
    def public_link(self, obj):
        if not obj.pk:
            return '—'
        return format_html('<a href="{0}" target="_blank">{0}</a>', obj.public_url())

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        form.instance.recalculate()


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        'invoice_no',
        'client',
        'date',
        'invoice_amount',
        'amount_received',
        'balance',
        'payment_status',
        'payment_method',
    )
    list_filter = ('payment_status', 'payment_method', 'date')
    search_fields = ('invoice_no', 'receipt_no', 'client_name', 'job_details', 'customer__company_name')
    readonly_fields = ('balance', 'created_at')
    date_hierarchy = 'date'
    raw_id_fields = ('customer', 'quote')


@admin.register(EmailTemplate)
class EmailTemplateAdmin(admin.ModelAdmin):
    list_display = ('get_key_display', 'subject', 'is_active')
    list_filter = ('is_active',)


@admin.register(NotificationRecipient)
class NotificationRecipientAdmin(admin.ModelAdmin):
    """Who else gets the staff alerts about quotes and overdue invoices."""

    # Two alerts can share a tick box, so each field is listed once.
    ALERT_FIELDS = tuple(dict.fromkeys(NotificationRecipient.FIELD_FOR_ALERT.values()))

    list_display = ('email', 'name', 'is_active', *ALERT_FIELDS)
    list_editable = ('is_active', *ALERT_FIELDS)
    search_fields = ('email', 'name')
    fieldsets = [
        (None, {'fields': ('email', 'name', 'is_active')}),
        ('Send an email when', {'fields': ALERT_FIELDS}),
    ]
    actions = ['send_test_email']

    def changelist_view(self, request, extra_context=None):
        office = ', '.join(settings.STAFF_NOTIFY_EMAILS)
        subtitle = 'These people get the staff emails as well as the usual staff and managers.'
        if office:
            subtitle += f' The office inbox ({office}) is set on the server and stays on.'
        return super().changelist_view(request, {'subtitle': subtitle, **(extra_context or {})})

    @admin.action(description='Send a test email to the selected')
    def send_test_email(self, request, queryset):
        recipients = list(queryset.values_list('email', flat=True))
        try:
            send_mail(
                'InkPro test email',
                'This is a test. InkPro notifications will arrive at this address.',
                settings.DEFAULT_FROM_EMAIL,
                recipients,
            )
        except Exception as exc:
            self.message_user(request, f'The test could not be sent: {exc}', messages.ERROR)
            return
        self.message_user(request, f'Test email sent to {", ".join(recipients)}.')


class ReportScheduleForm(forms.ModelForm):
    """Shows the send days as Monday-to-Sunday tick boxes."""

    send_days = forms.TypedMultipleChoiceField(
        label='Send on',
        choices=ReportSchedule.WEEKDAY_CHOICES,
        coerce=int,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=ReportSchedule._meta.get_field('send_days').help_text,
    )


@admin.register(ReportSchedule)
class ReportScheduleAdmin(admin.ModelAdmin):
    """When the management report goes out. There is only ever one schedule."""

    form = ReportScheduleForm
    fields = ('is_enabled', 'repeat', 'send_days', 'start_date', 'send_time', 'next_send', 'next_covers')
    readonly_fields = ('next_send', 'next_covers')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        # A list of one row is a click too many: open the schedule itself.
        from django.shortcuts import redirect

        schedule = ReportSchedule.load()
        return redirect(reverse('admin:main_reportschedule_change', args=[schedule.pk]))

    def response_change(self, request, obj):
        if '_send_now' not in request.POST:
            return super().response_change(request, obj)
        from django.http import HttpResponseRedirect

        from .weekly_report import active_recipients, period_label, send_report

        here = HttpResponseRedirect(request.path)
        recipients = active_recipients()
        if not recipients:
            self.message_user(
                request,
                'Schedule saved, but the report was not sent: add an active recipient under '
                'Report recipients first.',
                messages.WARNING,
            )
            return here
        index = obj.latest_index()
        try:
            send_report(obj, index, recipients)
        except Exception as exc:
            self.message_user(
                request, f'Schedule saved, but the report could not be sent: {exc}', messages.ERROR
            )
            return here
        self.message_user(
            request,
            f'Schedule saved. Report for {period_label(*obj.period(index))} sent to '
            f'{", ".join(recipients)}.',
        )
        return here

    @admin.display(description='Next report goes out')
    def next_send(self, obj):
        when = obj.next_send() if obj and obj.pk else None
        if when is None:
            return 'Never: the schedule is off.'
        from django.utils import timezone

        local = timezone.localtime(when)
        return f'{local:%A} {local.day} {local:%B %Y} at {local:%H:%M} (Apia)'

    @admin.display(description='It will cover')
    def next_covers(self, obj):
        when = obj.next_send() if obj and obj.pk else None
        if when is None:
            return '—'
        from .weekly_report import period_label

        index = max(obj.latest_index() + 1, 0)
        return period_label(*obj.period(index))


@admin.register(ReportRecipient)
class ReportRecipientAdmin(admin.ModelAdmin):
    """Who gets the management report, on the schedule set under Report schedule."""

    list_display = ('email', 'name', 'is_active', 'created_at')
    list_editable = ('is_active',)
    search_fields = ('email', 'name')
    actions = ['send_report_now']

    @admin.action(description='Send the latest report to the selected now')
    def send_report_now(self, request, queryset):
        from .weekly_report import period_label, send_report

        recipients = list(queryset.values_list('email', flat=True))
        schedule = ReportSchedule.load()
        index = schedule.latest_index()
        try:
            send_report(schedule, index, recipients)
        except Exception as exc:
            self.message_user(request, f'The report could not be sent: {exc}', messages.ERROR)
            return
        self.message_user(
            request,
            f'Report for {period_label(*schedule.period(index))} sent to {", ".join(recipients)}.',
        )


@admin.register(WeeklyReport)
class WeeklyReportAdmin(admin.ModelAdmin):
    """A log of the scheduled reports, one row per period. Rows are deleted after a week."""

    list_display = ('__str__', 'sent_at', 'attempts', 'short_error')
    readonly_fields = ('period_start', 'period_end', 'attempts', 'claimed_at', 'sent_at',
                       'recipients', 'error')

    def has_add_permission(self, request):
        return False

    @admin.display(description='Error')
    def short_error(self, obj):
        return (obj.error[:80] + '…') if len(obj.error) > 80 else (obj.error or '—')


# -- the Monday-to-Saturday weekly report --------------------------------------
@admin.register(WeeklySummarySchedule)
class WeeklySummaryScheduleAdmin(admin.ModelAdmin):
    """The day and time the weekly report goes out. There is only ever one schedule."""

    fields = ('is_enabled', 'send_day', 'send_time', 'next_send', 'next_covers')
    readonly_fields = ('next_send', 'next_covers')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        from django.shortcuts import redirect

        schedule = WeeklySummarySchedule.load()
        return redirect(reverse('admin:main_weeklysummaryschedule_change', args=[schedule.pk]))

    def response_change(self, request, obj):
        if '_send_now' not in request.POST:
            return super().response_change(request, obj)
        from django.http import HttpResponseRedirect

        from .weekly_report import period_label
        from .weekly_summary import active_recipients, latest_week_start, send_summary

        here = HttpResponseRedirect(request.path)
        recipients = active_recipients()
        if not recipients:
            self.message_user(
                request,
                'Schedule saved, but the report was not sent: add an active recipient under '
                'Weekly report recipients first.',
                messages.WARNING,
            )
            return here
        week_start = latest_week_start(obj)
        try:
            send_summary(week_start, recipients)
        except Exception as exc:
            self.message_user(
                request, f'Schedule saved, but the report could not be sent: {exc}', messages.ERROR
            )
            return here
        self.message_user(
            request,
            f'Schedule saved. Weekly report for {period_label(*obj.week_for(week_start))} sent to '
            f'{", ".join(recipients)}.',
        )
        return here

    @admin.display(description='Next report goes out')
    def next_send(self, obj):
        when = obj.next_send() if obj and obj.pk else None
        if when is None:
            return 'Never: the schedule is off.'
        from django.utils import timezone

        local = timezone.localtime(when)
        return f'{local:%A} {local.day} {local:%B %Y} at {local:%H:%M} (Apia)'

    @admin.display(description='It will cover')
    def next_covers(self, obj):
        when = obj.next_send() if obj and obj.pk else None
        if when is None:
            return '—'
        from django.utils import timezone

        from .weekly_report import period_label

        return period_label(*obj.week_for(timezone.localtime(when).date()))


@admin.register(WeeklySummaryRecipient)
class WeeklySummaryRecipientAdmin(admin.ModelAdmin):
    """Who gets the weekly report, on the day and time set under Weekly report schedule."""

    list_display = ('email', 'name', 'is_active', 'created_at')
    list_editable = ('is_active',)
    search_fields = ('email', 'name')
    actions = ['send_summary_now']

    @admin.action(description='Send the latest weekly report to the selected now')
    def send_summary_now(self, request, queryset):
        from .weekly_report import period_label
        from .weekly_summary import latest_week_start, send_summary

        recipients = list(queryset.values_list('email', flat=True))
        schedule = WeeklySummarySchedule.load()
        week_start = latest_week_start(schedule)
        try:
            send_summary(week_start, recipients)
        except Exception as exc:
            self.message_user(request, f'The weekly report could not be sent: {exc}', messages.ERROR)
            return
        self.message_user(
            request,
            f'Weekly report for {period_label(*schedule.week_for(week_start))} sent to '
            f'{", ".join(recipients)}.',
        )


@admin.register(WeeklySummaryLog)
class WeeklySummaryLogAdmin(admin.ModelAdmin):
    """A log of the weekly reports, one row per week. Rows are deleted after a week."""

    list_display = ('__str__', 'sent_at', 'attempts', 'short_error')
    readonly_fields = ('week_start', 'attempts', 'claimed_at', 'sent_at', 'recipients', 'error')

    def has_add_permission(self, request):
        return False

    @admin.display(description='Error')
    def short_error(self, obj):
        return (obj.error[:80] + '…') if len(obj.error) > 80 else (obj.error or '—')
