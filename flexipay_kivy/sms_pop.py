import ctypes
import json
import os
from ctypes import wintypes
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import re
import secrets
from string import Template
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SMSPOP_CAMPAIGNS_URL = "https://smspop.co.zw/api/campaigns"
DEFAULT_TEMPLATE = (
    "Hi $name, Flexi Pay received your payment of $amount on $payment_date. "
    "Account: $account_number. Reference: $transaction_reference. Thank you."
)


class SmsPopError(Exception):
    pass


class SmsPopConfigurationError(SmsPopError):
    pass


class SmsPopAuthError(SmsPopError):
    pass


@dataclass(frozen=True)
class SmsPopConfig:
    api_key: str
    sender_id: str


@dataclass(frozen=True)
class SmsResult:
    message: str
    message_id: str


@dataclass(frozen=True)
class BatchItem:
    payment: dict
    phone_digits: str
    message: str


@dataclass(frozen=True)
class BatchPlan:
    eligible: list
    skipped_no_consent: int
    skipped_already_sent: int
    skipped_sending: int
    skipped_invalid_phone: int
    skipped_template_error: int
    skipped_duplicate_phone: int
    errors: list

    @property
    def total_skipped(self):
        return (
            self.skipped_no_consent
            + self.skipped_already_sent
            + self.skipped_sending
            + self.skipped_invalid_phone
            + self.skipped_template_error
            + self.skipped_duplicate_phone
        )


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_transform(data, *, protect):
    if os.name != "nt":
        raise SmsPopConfigurationError(
            "Secure SMSPoP credential storage is only available on Windows."
        )

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    input_buffer = ctypes.create_string_buffer(data, len(data))
    input_blob = _DataBlob(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte)),
    )
    output_blob = _DataBlob()
    if protect:
        transform = crypt32.CryptProtectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        transform.restype = wintypes.BOOL
        succeeded = transform(
            ctypes.byref(input_blob),
            "Flexi Pay SMSPoP credentials",
            None,
            None,
            None,
            1,
            ctypes.byref(output_blob),
        )
    else:
        transform = crypt32.CryptUnprotectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.POINTER(_DataBlob),
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        transform.restype = wintypes.BOOL
        succeeded = transform(
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            1,
            ctypes.byref(output_blob),
        )
    if not succeeded:
        error = ctypes.WinError(ctypes.get_last_error())
        raise SmsPopConfigurationError(
            f"Windows could not {'protect' if protect else 'unlock'} "
            f"the saved SMSPoP credentials: {error}"
        ) from error

    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        local_free = kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
        local_free(ctypes.cast(output_blob.pbData, ctypes.c_void_p))


def validate_sms_pop_config(api_key, sender_id):
    api_key = str(api_key or "").strip()
    sender_id = str(sender_id or "").strip()
    missing = []
    if not api_key:
        missing.append("SMSPOP_API_KEY")
    if not sender_id:
        missing.append("SMSPOP_SENDER_ID")
    if missing:
        raise SmsPopConfigurationError(
            "Enter " + " and ".join(missing) + " in SMS settings."
        )
    if not re.fullmatch(r"[A-Za-z0-9]{3,11}", sender_id):
        raise SmsPopConfigurationError(
            "SMSPOP_SENDER_ID must be 3 to 11 letters or numbers."
        )
    return SmsPopConfig(api_key=api_key, sender_id=sender_id)


def save_sms_pop_credentials(path, api_key, sender_id):
    config = validate_sms_pop_config(api_key, sender_id)
    payload = json.dumps(
        {"api_key": config.api_key, "sender_id": config.sender_id}
    ).encode("utf-8")
    protected = _dpapi_transform(payload, protect=True)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(
        f"{path.name}.{secrets.token_hex(8)}.tmp"
    )
    try:
        temporary_path.write_bytes(protected)
        temporary_path.replace(path)
    except OSError:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return config


def load_saved_sms_pop_credentials(path):
    path = Path(path)
    try:
        protected = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SmsPopConfigurationError(
            f"Could not read saved SMSPoP credentials: {error}"
        ) from error

    payload = _dpapi_transform(protected, protect=False)
    try:
        credentials = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SmsPopConfigurationError(
            "Saved SMSPoP credentials are invalid. Enter them again in SMS settings."
        ) from error
    if not isinstance(credentials, dict):
        raise SmsPopConfigurationError(
            "Saved SMSPoP credentials are invalid. Enter them again in SMS settings."
        )
    return validate_sms_pop_config(
        credentials.get("api_key"),
        credentials.get("sender_id"),
    )


def clear_saved_sms_pop_credentials(path):
    try:
        Path(path).unlink()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise SmsPopConfigurationError(
            f"Could not remove saved SMSPoP credentials: {error}"
        ) from error
    return True


def _parse_env_value(value):
    value = value.strip()
    if value[:1] in {"'", '"'}:
        quote = value[0]
        end = value.find(quote, 1)
        if end == -1:
            raise SmsPopConfigurationError("A quoted value in .env is not closed.")
        return value[1:end]
    return value.partition(" #")[0].rstrip()


def load_sms_pop_config(env_path=None, *, credentials_path=None):
    if credentials_path is not None:
        saved_config = load_saved_sms_pop_credentials(credentials_path)
        if saved_config is not None:
            return saved_config

    env_values = {}
    env_path = Path(env_path or PROJECT_ROOT / ".env")
    if env_path.is_file():
        try:
            lines = env_path.read_text(encoding="utf-8-sig").splitlines()
        except OSError as error:
            raise SmsPopConfigurationError("Could not read the local .env file.") from error
        for line_number, line in enumerate(lines, start=1):
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            if entry.startswith("export "):
                entry = entry[7:].lstrip()
            key, separator, value = entry.partition("=")
            if not separator or not key.isidentifier():
                raise SmsPopConfigurationError(
                    f"Invalid .env entry on line {line_number}."
                )
            env_values[key] = _parse_env_value(value)

    api_key = os.environ.get("SMSPOP_API_KEY") or env_values.get("SMSPOP_API_KEY", "")
    sender_id = os.environ.get("SMSPOP_SENDER_ID") or env_values.get("SMSPOP_SENDER_ID", "")
    return validate_sms_pop_config(api_key, sender_id)


def normalize_zimbabwe_number(phone_number):
    digits = re.sub(r"\D", "", phone_number)
    if digits.startswith("0"):
        digits = "263" + digits[1:]
    elif not digits.startswith("263"):
        digits = "263" + digits
    if not re.fullmatch(r"263(?:71|72|77|78|79)\d{7}", digits):
        raise SmsPopError(
            "SMSPoP supports Zimbabwe Econet and NetOne mobile numbers only "
            "(+263 71, 72, 77, 78 or 79)."
        )
    return digits


def format_phone_number_for_display(phone_number):
    original = str(phone_number or "")
    try:
        return f"+{normalize_zimbabwe_number(original)}"
    except SmsPopError:
        return original


def prepare_batch_plan(
    payments,
    *,
    mode,
    template,
    include_sent=False,
    deduplicate_phone=False,
):
    eligible = []
    skipped_no_consent = 0
    skipped_already_sent = 0
    skipped_sending = 0
    skipped_invalid_phone = 0
    skipped_template_error = 0
    skipped_duplicate_phone = 0
    errors = []
    seen_phones = set()

    for payment in payments:
        if not payment.get("sms_consent"):
            skipped_no_consent += 1
            continue

        if mode == "receipt":
            status = payment.get("sms_status")
            if status == "sending":
                skipped_sending += 1
                continue
            if status == "sent" and not include_sent:
                skipped_already_sent += 1
                continue

        try:
            phone_digits = normalize_zimbabwe_number(payment.get("phone_number", ""))
        except SmsPopError as error:
            skipped_invalid_phone += 1
            if len(errors) < 5:
                errors.append(f"{payment.get('full_name', 'Client')}: {error}")
            continue

        if mode == "custom" and deduplicate_phone and phone_digits in seen_phones:
            skipped_duplicate_phone += 1
            continue

        try:
            message = render_receipt(payment, template)
        except SmsPopError as error:
            skipped_template_error += 1
            if len(errors) < 5:
                errors.append(f"{payment.get('full_name', 'Client')}: {error}")
            continue

        seen_phones.add(phone_digits)
        eligible.append(
            BatchItem(
                payment=payment,
                phone_digits=phone_digits,
                message=message,
            )
        )

    return BatchPlan(
        eligible=eligible,
        skipped_no_consent=skipped_no_consent,
        skipped_already_sent=skipped_already_sent,
        skipped_sending=skipped_sending,
        skipped_invalid_phone=skipped_invalid_phone,
        skipped_template_error=skipped_template_error,
        skipped_duplicate_phone=skipped_duplicate_phone,
        errors=errors,
    )


def render_receipt(payment, template):
    currency = str(payment.get("currency") or "USD").upper()
    amount = f"{currency} {Decimal(str(payment['amount_paid'])):,.2f}"
    context = {
        "name": payment["full_name"],
        "client_name": payment["full_name"],
        "phone_number": payment["phone_number"],
        "account_number": payment["account_number"],
        "amount": amount,
        "currency": currency,
        "payment_date": payment["payment_date"],
        "transaction_reference": payment["transaction_reference"],
        "payment_method": payment["payment_method"],
    }
    for key, value in payment["additional_fields"].items():
        variable = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
        if variable and variable not in context:
            context[variable] = str(value)
    try:
        message = Template(template).substitute(context)
    except (KeyError, ValueError) as error:
        raise SmsPopError(
            "The SMS template contains a missing or invalid placeholder."
        ) from error
    if not message.strip():
        raise SmsPopError("The SMS message is empty.")
    if len(message) > 2000:
        raise SmsPopError("SMSPoP messages cannot exceed 2,000 characters.")
    return message


def _provider_error_message(body):
    try:
        result = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "SMSPoP returned an unreadable error response."
    if isinstance(result, dict):
        return str(result.get("message") or result.get("error") or "")
    return ""


def send_message(config, phone_number, message, campaign_name):
    if not message.strip() or len(message) > 2000:
        raise SmsPopError("Enter a message between 1 and 2,000 characters.")
    if not campaign_name.strip() or len(campaign_name) > 255:
        raise SmsPopError("The campaign name must be 1 to 255 characters.")
    phone = normalize_zimbabwe_number(phone_number)
    payload = {
        "name": campaign_name,
        "message": message,
        "sender_id": config.sender_id,
        "contact_import_method": "manual",
        "manual_contacts": phone,
    }
    request = Request(
        SMSPOP_CAMPAIGNS_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.api_key}",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = _provider_error_message(error.read())
        text = f"SMSPoP returned HTTP {error.code}."
        if detail:
            text = f"{text} {detail}"
        if error.code in (401, 403):
            raise SmsPopAuthError(text) from error
        raise SmsPopError(text) from error
    except (URLError, TimeoutError) as error:
        raise SmsPopError(f"Could not reach SMSPoP: {error}") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SmsPopError("SMSPoP returned an invalid JSON response.") from error

    if not isinstance(result, dict):
        raise SmsPopError("SMSPoP returned an invalid response.")
    if result.get("success") is not True:
        raise SmsPopError(str(result.get("message") or "SMSPoP rejected the campaign."))
    data = result.get("data")
    contacts = data.get("contacts") if isinstance(data, dict) else None
    if not isinstance(contacts, list) or not contacts:
        raise SmsPopError("SMSPoP returned no recipient status.")
    recipient = contacts[0]
    if not isinstance(recipient, dict):
        raise SmsPopError("SMSPoP returned an invalid recipient status.")
    if str(recipient.get("status", "")).casefold() != "sent":
        raise SmsPopError(
            str(recipient.get("reason") or recipient.get("status") or "SMS was not accepted.")
        )
    return SmsResult(message=message, message_id=str(recipient.get("message_id", "")))
