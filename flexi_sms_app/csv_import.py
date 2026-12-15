import csv
import io
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils import timezone

from .validators import normalize_phone_number


ALIASES = {
    "client_name": {"name", "client_name", "customer_name", "full_name", "client"},
    "phone_number": {
        "phone",
        "phone_number",
        "contact",
        "contact_number",
        "mobile",
        "mobile_number",
        "telephone",
        "tel",
    },
    "account_number": {"account", "account_number", "loan_number", "client_number"},
    "amount_paid": {
        "amount",
        "amount_paid",
        "deposit",
        "deposit_amount",
        "payment_amount",
        "paid",
    },
    "currency": {"currency", "currency_code"},
    "payment_date": {"payment_date", "date", "date_paid", "deposit_date", "transaction_date"},
    "transaction_reference": {
        "transaction_reference",
        "reference",
        "reference_number",
        "receipt_number",
        "transaction_id",
    },
    "payment_method": {"payment_method", "method", "channel"},
    "sms_consent": {"sms_consent", "sms_opt_in", "sms_permission", "consent_to_sms"},
}
KNOWN_HEADERS = set().union(*ALIASES.values())
REQUIRED_FIELDS = ("client_name", "phone_number", "amount_paid")
TRUE_VALUES = {"1", "true", "yes", "y", "on", "consented", "opted in"}
FALSE_VALUES = {"0", "false", "no", "n", "off", "not consented", "opted out"}
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d")
MAX_ROWS = 5000


class CSVImportError(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("The CSV file could not be imported.")


@dataclass
class ImportedPayment:
    client_name: str
    phone_number: str
    account_number: str
    amount_paid: Decimal
    currency: str
    payment_date: date
    transaction_reference: str
    payment_method: str
    sms_consent: bool | None
    additional_fields: dict[str, str]


def normalize_header(value):
    ascii_value = (
        unicodedata.normalize("NFKD", value or "")
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    normalized = re.sub(r"[^a-z0-9]+", "_", ascii_value).strip("_")
    return normalized or (value or "").strip().casefold()


def _parse_date(value):
    value = value.strip()
    if not value:
        return timezone.localdate()
    for date_format in DATE_FORMATS:
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            continue
    raise ValueError("use YYYY-MM-DD or DD/MM/YYYY for the payment date")


def _parse_consent(value):
    normalized = value.strip().casefold()
    if not normalized:
        return None
    if normalized in TRUE_VALUES:
        return True
    if normalized in FALSE_VALUES:
        return False
    raise ValueError("SMS consent must be yes/no or true/false")


def parse_csv_upload(uploaded_file):
    try:
        contents = uploaded_file.read().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise CSVImportError(["The file must use UTF-8 encoding."]) from error

    try:
        reader = csv.DictReader(io.StringIO(contents, newline=""))
        raw_headers = reader.fieldnames
    except csv.Error as error:
        raise CSVImportError([f"Invalid CSV: {error}"]) from error

    if not raw_headers:
        raise CSVImportError(["The CSV file is empty or has no header row."])

    headers = [header.strip() if header else "" for header in raw_headers]
    normalized_headers = [normalize_header(header) for header in headers]
    if any(not header for header in normalized_headers):
        raise CSVImportError(["Every CSV column must have a header."])
    if len(set(normalized_headers)) != len(normalized_headers):
        raise CSVImportError(["Column headers must be unique after normalization."])
    reader.fieldnames = headers

    field_headers = {}
    for field, aliases in ALIASES.items():
        field_headers[field] = next(
            (header for header, normalized in zip(headers, normalized_headers) if normalized in aliases),
            None,
        )

    missing = [field for field in REQUIRED_FIELDS if not field_headers[field]]
    if missing:
        labels = {
            "client_name": "client name",
            "phone_number": "phone number",
            "amount_paid": "amount paid",
        }
        raise CSVImportError(
            ["Missing required column(s): " + ", ".join(labels[field] for field in missing)]
        )

    rows = []
    errors = []
    for row_number, row in enumerate(reader, start=2):
        if row_number > MAX_ROWS + 1:
            errors.append(f"CSV has more than {MAX_ROWS} data rows.")
            break
        if row is None:
            continue
        if None in row:
            errors.append(f"Row {row_number}: has more values than the header.")
            continue
        if all(not (value or "").strip() for value in row.values()):
            continue

        values = {key: (value or "").strip() for key, value in row.items() if key is not None}
        try:
            name = values.get(field_headers["client_name"], "").strip()
            if not name:
                raise ValueError("client name is required")
            phone_number = normalize_phone_number(values.get(field_headers["phone_number"], ""))

            amount_text = values.get(field_headers["amount_paid"], "").replace(",", "").strip()
            try:
                amount_paid = Decimal(amount_text)
            except InvalidOperation as error:
                raise ValueError("amount paid must be a valid number") from error
            if not amount_paid.is_finite() or amount_paid <= 0:
                raise ValueError("amount paid must be greater than zero")
            if amount_paid.as_tuple().exponent < -2:
                raise ValueError("amount paid can have at most two decimal places")
            if amount_paid.adjusted() > 9:
                raise ValueError("amount paid is too large")
            amount_paid = amount_paid.quantize(Decimal("0.01"))

            currency = values.get(field_headers["currency"], "").upper()
            if currency and not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError("currency must be a three-letter code")

            payment_date = _parse_date(values.get(field_headers["payment_date"], ""))
            consent_header = field_headers["sms_consent"]
            sms_consent = (
                _parse_consent(values.get(consent_header, ""))
                if consent_header
                else None
            )
            account_number = values.get(field_headers["account_number"], "")
            transaction_reference = values.get(
                field_headers["transaction_reference"], ""
            )
            payment_method = values.get(field_headers["payment_method"], "")
            for label, value, max_length in (
                ("client name", name, 200),
                ("account number", account_number, 100),
                ("transaction reference", transaction_reference, 100),
                ("payment method", payment_method, 100),
            ):
                if len(value) > max_length:
                    raise ValueError(f"{label} must be {max_length} characters or fewer")

            additional_fields = {
                header: values[header]
                for header, normalized in zip(headers, normalized_headers)
                if normalized not in KNOWN_HEADERS and values.get(header)
            }
            rows.append(
                ImportedPayment(
                    client_name=name,
                    phone_number=phone_number,
                    account_number=account_number,
                    amount_paid=amount_paid,
                    currency=currency,
                    payment_date=payment_date,
                    transaction_reference=transaction_reference,
                    payment_method=payment_method,
                    sms_consent=sms_consent,
                    additional_fields=additional_fields,
                )
            )
        except ValidationError as error:
            errors.append(f"Row {row_number}: {'; '.join(error.messages)}")
        except (ValueError, TypeError) as error:
            errors.append(f"Row {row_number}: {error}")

    if errors:
        raise CSVImportError(errors)
    if not rows:
        raise CSVImportError(["The CSV contains no payment rows to import."])
    return rows
