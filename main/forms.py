"""Forms for the public quote wizard, the customer account area and staff screens."""

from decimal import Decimal

from django import forms
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)
from django.contrib.auth.models import User

from . import pricing
from .models import Customer, Invoice, Payment, PricingRule, Quote, QuoteItem, ServiceCategory

INPUT = (
    'w-full rounded-lg border border-white/15 bg-black/40 px-4 py-3 text-white '
    'placeholder-white/40 focus:border-ink-yellow focus:outline-none focus:ring-2 '
    'focus:ring-ink-yellow/40 transition'
)
LIGHT_INPUT = (
    'w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 text-zinc-900 '
    'focus:border-ink-yellow focus:outline-none focus:ring-2 focus:ring-ink-yellow/40'
)


def style(fields, css=INPUT):
    for field in fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs.setdefault('class', 'h-5 w-5 rounded accent-ink-yellow')
        elif isinstance(widget, (forms.FileInput, forms.ClearableFileInput)):
            widget.attrs.setdefault(
                'class',
                'w-full text-sm text-white/70 file:mr-4 file:rounded-full file:border-0 '
                'file:bg-ink-yellow file:px-4 file:py-2 file:text-sm file:font-bold '
                'file:text-black hover:file:bg-yellow-300',
            )
        else:
            widget.attrs.setdefault('class', css)


class QuoteItemForm(forms.ModelForm):
    """Step 2/3 of the wizard — pick an option, size it and set a quantity."""

    class Meta:
        model = QuoteItem
        fields = ['pricing_rule', 'quantity', 'width_m', 'height_m', 'customer_brief', 'artwork']
        widgets = {
            # `:min` is bound by Alpine to the chosen rule's minimum. Without it
            # the field inherits min=0 from PositiveIntegerField and the browser
            # happily accepts a quantity the server is about to reject.
            'quantity': forms.NumberInput(
                attrs={
                    'min': 1,
                    'x-model.number': 'quantity',
                    ':min': 'current ? current.minQty : 1',
                }
            ),
            'width_m': forms.NumberInput(
                attrs={'step': '0.01', 'min': '0', 'placeholder': 'e.g. 2.5', 'x-model.number': 'width'}
            ),
            'height_m': forms.NumberInput(
                attrs={'step': '0.01', 'min': '0', 'placeholder': 'e.g. 1', 'x-model.number': 'height'}
            ),
            'customer_brief': forms.Textarea(
                attrs={
                    'rows': 4,
                    'maxlength': 2000,
                    'placeholder': 'The wording you want printed, colours, fonts, where it will '
                    'be displayed, any examples you like…',
                }
            ),
        }

    def __init__(self, *args, category=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.category = category
        rules = PricingRule.objects.filter(is_active=True)
        if category is not None:
            rules = rules.filter(category=category)
        self.fields['pricing_rule'].queryset = rules
        self.fields['pricing_rule'].empty_label = 'Choose an option…'
        self.fields['pricing_rule'].label = 'Option'
        self.fields['width_m'].label = 'Width (metres)'
        self.fields['height_m'].label = 'Height (metres)'
        self.fields['customer_brief'].label = 'Describe what you want (optional)'
        self.fields['artwork'].label = 'Artwork or reference image (optional)'
        self.fields['artwork'].required = False
        style(self.fields)

    def clean_artwork(self):
        from .uploads import validate_artwork

        artwork = self.cleaned_data.get('artwork')
        # Only a fresh upload is checked; a file already on the item stays.
        if artwork and hasattr(artwork, 'content_type'):
            validate_artwork(artwork)
        return artwork

    def clean(self):
        cleaned = super().clean()
        rule = cleaned.get('pricing_rule')
        quantity = cleaned.get('quantity') or 0
        if not rule:
            return cleaned

        if quantity < rule.min_qty:
            # Deliberately no unit_label here: it is "each" for most rules, and
            # "a minimum order of 10 each" does not read as English.
            self.add_error(
                'quantity',
                f'This option has a minimum order of {rule.min_qty}. '
                f'Enter {rule.min_qty} or more to continue.',
            )
        if rule.requires_dimensions:
            for field in ('width_m', 'height_m'):
                if not cleaned.get(field):
                    self.add_error(field, 'Required for size-based pricing.')
        return cleaned

    def save(self, quote, commit=True):
        item = super().save(commit=False)
        rule = item.pricing_rule
        item.quote = quote
        item.category = rule.category
        item.description = f'{rule.category.name} — {rule.name}'
        listed = rule.listed_price(item.width_m, item.height_m)
        if rule.gst_inclusive:
            # The customer pays the card price; GST is backed out of the line
            # total (QuoteItem.save), so the quote adds up to the card exactly.
            item.total_inc_gst = pricing.money(listed * (item.quantity or 0))
        else:
            item.unit_price = listed
        item.display_order = quote.items.count()
        if commit:
            item.save()
        return item


class QuoteSubmitForm(forms.ModelForm):
    """Final wizard step — who we're quoting and how fast they need it."""

    class Meta:
        model = Quote
        fields = ['guest_name', 'guest_email', 'guest_phone', 'customer_notes', 'is_urgent']
        labels = {
            'guest_name': 'Your name',
            'guest_email': 'Email',
            'guest_phone': 'Phone',
            'customer_notes': 'Anything else we should know?',
            'is_urgent': 'I need this urgently (same-day / rush)',
        }
        widgets = {
            'customer_notes': forms.Textarea(
                attrs={'rows': 4, 'placeholder': 'Deadlines, colours, delivery details…'}
            ),
            'is_urgent': forms.CheckboxInput(attrs={'x-model': 'urgent'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        for field in ('guest_name', 'guest_email'):
            self.fields[field].required = True
        self.prefill_from(user)
        style(self.fields)

    def prefill_from(self, user):
        """Seed the contact fields from the signed-in account.

        Writes into ``self.initial`` rather than ``field.initial``. This is a
        ModelForm, so Django has already populated ``self.initial`` from
        ``model_to_dict(instance)``, and ``get_initial_for_field`` reads
        ``self.initial.get(name, field.initial)`` — a draft quote's blank
        ``guest_name`` is an empty string that is *present* in that dict, so
        the field-level default is never consulted and the prefill silently
        does nothing.

        Only blank fields are filled, so anything the visitor typed before
        signing in survives.
        """
        if user is None or not user.is_authenticated:
            return

        customer = getattr(user, 'customer', None)
        # The field is labelled "Your name", so prefer the person over the
        # company. `display_name` puts the company first, which is right for
        # identifying an account but wrong for asking who we are quoting.
        name = (
            (customer.name if customer else '')
            or user.get_full_name()
            or (customer.company_name if customer else '')
            or user.get_username()
        )

        candidates = {
            'guest_name': name,
            'guest_email': (customer.contact_email if customer else '') or user.email,
            'guest_phone': customer.phone if customer else '',
        }
        for field, value in candidates.items():
            if value and not self.initial.get(field):
                self.initial[field] = value


class StaffQuoteItemForm(forms.ModelForm):
    """Inline row on the staff review screen — prices and copy are editable."""

    class Meta:
        model = QuoteItem
        fields = [
            'description', 'customer_brief', 'size', 'width_m', 'height_m',
            'rate_per_m2', 'quantity', 'unit_price', 'total_inc_gst', 'price_each_inc_gst',
        ]
        widgets = {
            'description': forms.TextInput(attrs={'class': LIGHT_INPUT}),
            'customer_brief': forms.Textarea(
                attrs={'rows': 2, 'class': LIGHT_INPUT + ' text-xs',
                       'placeholder': 'Note shown under the description, e.g. Location: Apia'}
            ),
            'size': forms.TextInput(attrs={'class': LIGHT_INPUT}),
            'width_m': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'class': LIGHT_INPUT}),
            'height_m': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'class': LIGHT_INPUT}),
            'rate_per_m2': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'class': LIGHT_INPUT}),
            'quantity': forms.NumberInput(attrs={'min': 0, 'class': LIGHT_INPUT}),
            'unit_price': forms.NumberInput(attrs={'step': '0.01', 'class': LIGHT_INPUT}),
            'total_inc_gst': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'class': LIGHT_INPUT}),
            'price_each_inc_gst': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'class': LIGHT_INPUT}),
        }


StaffQuoteItemFormSet = forms.modelformset_factory(
    QuoteItem, form=StaffQuoteItemForm, extra=0, can_delete=True
)


class StaffQuoteForm(forms.ModelForm):
    """Quote-level adjustments staff can make during review."""

    #: Contact fields, rendered in their own "Client" block on the review screen.
    CLIENT_FIELDS = ('guest_name', 'guest_email', 'guest_phone')

    class Meta:
        model = Quote
        fields = [
            'guest_name', 'guest_email', 'guest_phone',
            'project_title', 'normal_rate', 'urgent_fee', 'discount', 'total_override',
            'valid_until', 'staff_notes',
        ]
        labels = {
            'guest_name': 'Client name',
            'guest_email': 'Client email',
            'guest_phone': 'Client phone',
        }
        help_texts = {
            'guest_email': 'Where Approve & send emails the quote.',
        }
        widgets = {
            'normal_rate': forms.NumberInput(
                attrs={'step': '0.01', 'min': '0', 'placeholder': 'e.g. 140.00 — blank for no special rate'}
            ),
            'urgent_fee': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}),
            'discount': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}),
            'total_override': forms.NumberInput(
                attrs={'step': '0.01', 'placeholder': 'Leave blank to use the calculated total'}
            ),
            'valid_until': forms.DateInput(attrs={'type': 'date'}),
            'staff_notes': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A linked customer account supplies the contact details, so they are
        # edited on the account, not here.
        if self.instance.customer_id:
            for name in self.CLIENT_FIELDS:
                del self.fields[name]
        style(self.fields, LIGHT_INPUT)

    def client_fields(self):
        return [self[name] for name in self.CLIENT_FIELDS if name in self.fields]

    def adjustment_fields(self):
        return [field for field in self if field.name not in self.CLIENT_FIELDS]


class StaffQuoteItemAddForm(forms.ModelForm):
    """Lets staff append an adjustment or extra line to a customer's quote."""

    class Meta:
        model = QuoteItem
        fields = ['category', 'description', 'size', 'quantity', 'unit_price']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].queryset = ServiceCategory.objects.filter(is_active=True)
        style(self.fields, LIGHT_INPUT)


class StaffManualQuoteForm(forms.ModelForm):
    """Header of a quote staff write themselves, e.g. one taken over the phone."""

    class Meta:
        model = Quote
        fields = [
            'customer', 'guest_name', 'guest_email', 'guest_phone', 'project_title',
            'normal_rate', 'is_urgent', 'urgent_fee', 'discount', 'valid_until', 'staff_notes',
        ]
        labels = {
            'customer': 'Existing customer (optional)',
            'guest_name': 'Client name',
            'guest_email': 'Email',
            'guest_phone': 'Phone',
            'project_title': 'Job summary',
            'normal_rate': 'Normal rate per m² (optional)',
            'is_urgent': 'Rush job',
        }
        help_texts = {
            'guest_name': 'Business or person the quote is prepared for.',
            'guest_email': 'Needed to email the quote; leave blank to just download the PDF.',
            'normal_rate': 'Set this when the lines are at a special rate — the PDF then shows the saving.',
        }
        widgets = {
            'project_title': forms.TextInput(attrs={'placeholder': 'e.g. 17 shopfront signs across Upolu'}),
            'normal_rate': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'placeholder': 'e.g. 140.00'}),
            'urgent_fee': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}),
            'discount': forms.NumberInput(attrs={'step': '0.01', 'min': '0'}),
            'valid_until': forms.DateInput(attrs={'type': 'date'}),
            'staff_notes': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['customer'].required = False
        self.fields['customer'].empty_label = '— New / walk-in client —'
        style(self.fields, LIGHT_INPUT)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('customer') and not (cleaned.get('guest_name') or '').strip():
            self.add_error('guest_name', 'Give a client name or pick an existing customer.')
        return cleaned


class StaffManualLineForm(forms.ModelForm):
    """One line of a staff-written quote.

    Detailed lines are sized at a rate per m², or carry a unit price. A quick
    quote (``quick=True``) needs only a description, a quantity and the
    GST-inclusive price each, with an optional size label; the line total is
    price each × quantity and GST is backed out of it.
    """

    #: Fields only a detailed line uses; a quick line clears them.
    DETAILED_ONLY = ('category', 'width_m', 'height_m', 'rate_per_m2', 'unit_price')

    class Meta:
        model = QuoteItem
        fields = [
            'category', 'description', 'customer_brief', 'width_m', 'height_m', 'size',
            'rate_per_m2', 'quantity', 'unit_price', 'price_each_inc_gst',
        ]
        labels = {
            'customer_brief': 'Note',
            'width_m': 'Width (m)',
            'height_m': 'Height (m)',
            'size': 'Size label',
            'rate_per_m2': 'Rate / m²',
            'quantity': 'Qty',
            'unit_price': 'Unit price',
            'price_each_inc_gst': 'Price each (incl. GST)',
        }
        widgets = {
            'description': forms.TextInput(attrs={'placeholder': 'e.g. Shop Signage — Apolima Store'}),
            'customer_brief': forms.TextInput(attrs={'placeholder': 'e.g. Location: Mulifanua Wharf'}),
            'width_m': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'data-calc': 'width'}),
            'height_m': forms.NumberInput(attrs={'step': '0.001', 'min': '0', 'data-calc': 'height'}),
            'size': forms.TextInput(attrs={'placeholder': 'Auto from W × H'}),
            'rate_per_m2': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'data-calc': 'rate'}),
            'quantity': forms.NumberInput(attrs={'min': 1, 'data-calc': 'qty'}),
            'unit_price': forms.NumberInput(
                attrs={'step': '0.01', 'min': '0', 'data-calc': 'unit', 'placeholder': 'If not sized'}
            ),
            'price_each_inc_gst': forms.NumberInput(
                attrs={'step': '0.01', 'min': '0', 'data-calc': 'each', 'placeholder': 'e.g. 115.00'}
            ),
        }

    def __init__(self, *args, quick=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.quick = quick
        self.fields['category'].queryset = ServiceCategory.objects.filter(is_active=True)
        self.fields['category'].required = False
        self.fields['category'].empty_label = 'Custom work'
        self.fields['unit_price'].required = False
        self.fields['price_each_inc_gst'].required = False
        style(self.fields, LIGHT_INPUT)

    def clean(self):
        cleaned = super().clean()
        if self.quick:
            return self._clean_quick(cleaned)
        cleaned['price_each_inc_gst'] = None
        width, height = cleaned.get('width_m'), cleaned.get('height_m')
        rate, unit = cleaned.get('rate_per_m2'), cleaned.get('unit_price')
        if bool(width) != bool(height):
            self.add_error('height_m' if width else 'width_m', 'Give both width and height.')
        if rate is not None and not (width and height):
            self.add_error('rate_per_m2', 'A rate per m² needs a width and height.')
        if rate is None and not unit:
            self.add_error('unit_price', 'Give a rate per m² (with a size) or a unit price.')
        return cleaned

    def _clean_quick(self, cleaned):
        for name in self.DETAILED_ONLY:
            cleaned[name] = None
        if not cleaned.get('quantity'):
            self.add_error('quantity', 'Enter a quantity of 1 or more.')
        each = cleaned.get('price_each_inc_gst')
        if each is None:
            self.add_error('price_each_inc_gst', 'Enter the price each for this line.')
        elif each <= 0:
            self.add_error('price_each_inc_gst', 'The price must be more than zero.')
        return cleaned


StaffManualLineFormSet = forms.modelformset_factory(
    QuoteItem, form=StaffManualLineForm, extra=0, min_num=1, validate_min=True
)


class InvoiceForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = [
            'date',
            'customer',
            'client_name',
            'job_details',
            'qty',
            'invoice_no',
            'invoice_amount',
            'receipt_no',
            'amount_received',
            'payment_method',
            'payment_status',
            'status_is_manual',
            'client_email',
            'notes',
        ]
        labels = {
            'client_email': 'Client email',
            'status_is_manual': 'Set the payment status by hand',
        }
        widgets = {
            'date': forms.DateInput(attrs={'type': 'date'}),
            'job_details': forms.Textarea(attrs={'rows': 2}),
            'notes': forms.Textarea(attrs={'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['customer'].required = False
        style(self.fields, LIGHT_INPUT)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('customer') and not (cleaned.get('client_name') or '').strip():
            self.add_error('client_name', 'Give either a customer record or a client name.')
        return cleaned


class PaymentForm(forms.ModelForm):
    """Record money received against one register entry."""

    class Meta:
        model = Payment
        fields = ['amount', 'date', 'method', 'receipt_no', 'note']
        labels = {'method': 'Payment method', 'receipt_no': 'Receipt no.'}
        widgets = {
            'amount': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'}),
            'date': forms.DateInput(attrs={'type': 'date'}),
            'note': forms.TextInput(attrs={'placeholder': 'Optional, e.g. deposit'}),
        }

    def __init__(self, *args, invoice=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.invoice = invoice
        if invoice is not None and invoice.balance > 0 and not self.is_bound:
            self.initial.setdefault('amount', invoice.balance)
        style(self.fields, LIGHT_INPUT)

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise forms.ValidationError('Enter an amount greater than zero.')
        if self.invoice is not None and amount > max(self.invoice.balance, 0):
            raise forms.ValidationError(
                f'That is more than the ${self.invoice.balance:,.2f} still owing. '
                'Raise the invoice amount first if the job grew.'
            )
        return amount


class CustomerProfileForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ['name', 'company_name', 'phone', 'address', 'customer_type']
        widgets = {'address': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style(self.fields)


class SignUpForm(UserCreationForm):
    """Account creation that also provisions the linked Customer record."""

    email = forms.EmailField(required=True)
    name = forms.CharField(max_length=200, required=False, label='Name')
    company_name = forms.CharField(max_length=200, required=False, label='Company (optional)')
    phone = forms.CharField(max_length=50, required=False)

    class Meta:
        model = User
        fields = ['username', 'email', 'password1', 'password2']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style(self.fields)

    def clean_username(self):
        """Reject a username that differs from an existing one only by case.

        Django's own uniqueness check is already case-insensitive, but doing it
        here lets us give a message that points at the way out — signing in or
        resetting the password — instead of a dead end.
        """
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(
                'That username is already taken. Try signing in instead, '
                'or reset your password if you have forgotten it.'
            )
        return username

    def clean_email(self):
        # Stored lowercase so the address is unambiguous for password resets
        # and for matching guest quotes raised before the account existed.
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                'An account already uses that email address. Try signing in, '
                'or reset your password if you have forgotten it.'
            )
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        if commit:
            user.save()
            Customer.objects.create(
                user=user,
                name=self.cleaned_data.get('name', ''),
                email=user.email,
                company_name=self.cleaned_data.get('company_name', ''),
                phone=self.cleaned_data.get('phone', ''),
                customer_type=(
                    Customer.BUSINESS
                    if self.cleaned_data.get('company_name')
                    else Customer.INDIVIDUAL
                ),
            )
        return user


class ContactForm(forms.Form):
    name = forms.CharField(max_length=200)
    email = forms.EmailField()
    phone = forms.CharField(max_length=50, required=False)
    message = forms.CharField(widget=forms.Textarea(attrs={'rows': 5}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style(self.fields)


class QuotePriceProbeForm(forms.Form):
    """Backs the live-pricing endpoint the wizard calls as fields change."""

    pricing_rule = forms.ModelChoiceField(queryset=PricingRule.objects.filter(is_active=True))
    quantity = forms.IntegerField(min_value=0, initial=1)
    width_m = forms.DecimalField(required=False, min_value=Decimal('0'))
    height_m = forms.DecimalField(required=False, min_value=Decimal('0'))


class StyledAuthenticationForm(AuthenticationForm):
    """Sign-in form. Accepts a username or an email address, either case."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = 'Username or email'
        self.fields['username'].widget.attrs.update(
            {'autocomplete': 'username', 'autofocus': True}
        )
        self.fields['password'].widget.attrs['autocomplete'] = 'current-password'
        style(self.fields)

    def clean(self):
        from .auth_backends import login_locked

        username = (self.cleaned_data.get('username') or '').strip()
        if username and login_locked(self.request, username):
            raise forms.ValidationError(
                'Too many sign-in attempts. Please wait 15 minutes and try again, '
                'or reset your password.',
                code='locked',
            )
        return super().clean()


class StyledPasswordResetForm(PasswordResetForm):
    """Ask for the address to send a reset link to."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['email'].label = 'Your email address'
        self.fields['email'].widget.attrs.update(
            {'autocomplete': 'email', 'placeholder': 'you@example.com', 'autofocus': True}
        )
        style(self.fields)


class StyledSetPasswordForm(SetPasswordForm):
    """Choose a new password from a reset link."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            self.fields[name].widget.attrs['autocomplete'] = 'new-password'
        style(self.fields)


class StyledPasswordChangeForm(PasswordChangeForm):
    """Change a password while signed in."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['old_password'].widget.attrs['autocomplete'] = 'current-password'
        for name in ('new_password1', 'new_password2'):
            self.fields[name].widget.attrs['autocomplete'] = 'new-password'
        style(self.fields)
