from django import forms
from django.core.validators import RegexValidator
from django.utils import timezone

from .validators import normalize_phone_number


class PaymentEntryForm(forms.Form):
    client_name = forms.CharField(
        label="Client name",
        max_length=200,
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
    )
    phone_number = forms.CharField(
        label="Contact number",
        max_length=20,
        widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
    )
    account_number = forms.CharField(
        label="Account / loan number",
        max_length=100,
        required=False,
    )
    amount_paid = forms.DecimalField(
        label="Amount paid",
        min_value=0.01,
        max_digits=12,
        decimal_places=2,
    )
    currency = forms.CharField(
        label="Currency code (optional)",
        max_length=3,
        required=False,
        help_text="For example, KES or UGX.",
        validators=[
            RegexValidator(
                regex=r"^[A-Za-z]{3}$",
                message="Enter a three-letter currency code.",
            )
        ],
    )
    payment_date = forms.DateField(
        label="Payment date",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    transaction_reference = forms.CharField(
        label="Transaction / receipt reference",
        max_length=100,
        required=False,
    )
    payment_method = forms.CharField(
        label="Payment method",
        max_length=100,
        required=False,
    )
    sms_consent = forms.BooleanField(
        label="The client has agreed to receive payment SMS notifications",
        required=False,
    )

    def clean_phone_number(self):
        return normalize_phone_number(self.cleaned_data["phone_number"])

    def clean_currency(self):
        return self.cleaned_data["currency"].upper()


class CSVUploadForm(forms.Form):
    file = forms.FileField(
        label="CSV file",
        help_text="Maximum 5 MB. Include client name, phone number and amount paid.",
    )

    def clean_file(self):
        uploaded_file = self.cleaned_data["file"]
        if uploaded_file.size > 5 * 1024 * 1024:
            raise forms.ValidationError("The CSV file must be 5 MB or smaller.")
        if not uploaded_file.name.lower().endswith(".csv"):
            raise forms.ValidationError("Upload a .csv file.")
        return uploaded_file
