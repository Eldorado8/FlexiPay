import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
import unicodedata
from pathlib import Path


ALIASES = {
    "client_name": {"name", "client_name", "customer_name", "full_name", "client"},
    "phone_number": {
        "phone", "phone_number", "contact", "contact_number", "mobile",
        "mobile_number", "telephone", "tel",
    },
    "account_number": {"account", "account_number", "loan_number", "client_number"},
    "amount_paid": {
        "amount", "amount_paid", "deposit", "deposit_amount", "payment_amount", "paid",
    },
    "currency": {"currency", "currency_code"},
    "payment_date": {
        "payment_date", "date", "date_paid", "deposit_date", "transaction_date",
    },
    "transaction_reference": {
        "transaction_reference", "reference", "reference_number",
        "receipt_number", "transaction_id",
    },
    "payment_method": {"payment_method", "method", "channel"},
    "sms_consent": {"sms_consent", "sms_opt_in", "sms_permission", "consent_to_sms"},
}
KNOWN_HEADERS = set().union(*ALIASES.values())
CSV_TEMPLATE_HEADERS = (
    "name",
    "phone_number",
    "account_number",
    "amount_paid",
    "payment_date",
    "transaction_reference",
    "payment_method",
    "sms_consent",
)
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d")
TRUE_VALUES = {"1", "true", "yes", "y", "on", "consented", "opted in"}
FALSE_VALUES = {"0", "false", "no", "n", "off", "not consented", "opted out"}
MAX_ROWS = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024


class CsvImportError(Exception):
    pass


def normalize_header(value):
    ascii_value = unicodedata.normalize("NFKD", value or "")
    ascii_value = ascii_value.encode("ascii", "ignore").decode("ascii").lower()
    normalized = re.sub(r"[^a-z0-9]+", "_", ascii_value).strip("_")
    return normalized or (value or "").strip().casefold()


def write_csv_template(path):
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_TEMPLATE_HEADERS)
    return Path(path)


def _parse_date(value):
    value = value.strip()
    if not value:
        return date.today()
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


def parse_csv(path):
    try:
        if Path(path).stat().st_size > MAX_FILE_BYTES:
            raise CsvImportError("The CSV file must be 5 MB or smaller.")
        with open(path, encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            headers = reader.fieldnames
            if not headers:
                raise CsvImportError("The CSV is empty or has no header row.")
            normalized = [normalize_header(item) for item in headers]
            if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
                raise CsvImportError("CSV column headers must be present and unique.")

            columns = {}
            for name, aliases in ALIASES.items():
                columns[name] = next(
                    (header for header, key in zip(headers, normalized) if key in aliases),
                    None,
                )
            required = ("client_name", "phone_number", "amount_paid")
            missing = [field for field in required if columns[field] is None]
            if missing:
                labels = {
                    "client_name": "client name",
                    "phone_number": "phone number",
                    "amount_paid": "amount paid",
                }
                raise CsvImportError(
                    "Missing required column(s): "
                    + ", ".join(labels[item] for item in missing)
                )

            records = []
            errors = []
            for row_number, row in enumerate(reader, start=2):
                if row_number > MAX_ROWS + 1:
                    errors.append(f"CSV has more than {MAX_ROWS} data rows.")
                    break
                if None in row:
                    errors.append(f"Row {row_number}: more values than headers.")
                    continue
                values = {key: (value or "").strip() for key, value in row.items()}
                if not any(values.values()):
                    continue
                try:
                    name = values[columns["client_name"]]
                    phone = re.sub(r"[\s().-]", "", values[columns["phone_number"]])
                    digits = phone[1:] if phone.startswith("+") else phone
                    if not name or not digits.isdigit() or not 7 <= len(digits) <= 15:
                        raise ValueError("client name and a valid phone number are required")

                    amount_text = values[columns["amount_paid"]].replace(",", "")
                    try:
                        amount = Decimal(amount_text)
                    except InvalidOperation as error:
                        raise ValueError("amount paid must be a valid number") from error
                    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
                        raise ValueError("amount paid must be positive with at most two decimals")
                    if amount.adjusted() > 9:
                        raise ValueError("amount paid is too large")

                    account = values.get(columns["account_number"], "")
                    reference = values.get(columns["transaction_reference"], "")
                    method = values.get(columns["payment_method"], "")
                    if len(name) > 200 or len(account) > 100 or len(reference) > 100 or len(method) > 100:
                        raise ValueError("a client, account, reference, or method field is too long")

                    consent_column = columns["sms_consent"]
                    consent = (
                        _parse_consent(values.get(consent_column, ""))
                        if consent_column
                        else None
                    )
                    extras = {
                        header: values[header]
                        for header, key in zip(headers, normalized)
                        if key not in KNOWN_HEADERS and values.get(header)
                    }
                    records.append(
                        {
                            "client_name": name,
                            "phone_number": phone,
                            "account_number": account,
                            "amount_paid": amount.quantize(Decimal("0.01")),
                            "currency": "USD",
                            "payment_date": _parse_date(
                                values.get(columns["payment_date"], "")
                            ),
                            "transaction_reference": reference,
                            "payment_method": method,
                            "sms_consent": consent,
                            "additional_fields": extras,
                        }
                    )
                except (ValueError, TypeError) as error:
                    errors.append(f"Row {row_number}: {error}")
    except UnicodeDecodeError as error:
        raise CsvImportError("The CSV file must use UTF-8 encoding.") from error
    except csv.Error as error:
        raise CsvImportError(f"Invalid CSV: {error}") from error
    except OSError as error:
        raise CsvImportError(f"Could not read the CSV file: {error}") from error

    if errors:
        raise CsvImportError("\n".join(errors[:20]))
    if not records:
        raise CsvImportError("The CSV contains no payment rows.")
    return records
