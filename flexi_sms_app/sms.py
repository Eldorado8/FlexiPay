import json
import re
from dataclasses import dataclass
from string import Template
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings


SMSPOP_CAMPAIGNS_URL = "https://smspop.co.zw/api/campaigns"


class SmsConfigurationError(Exception):
    pass


class SmsDeliveryError(Exception):
    pass


@dataclass
class SmsResult:
    message: str
    message_id: str


def validate_sms_configuration():
    if not settings.SMSPOP_API_KEY:
        raise SmsConfigurationError(
            "Set SMSPOP_API_KEY in .env before sending SMS."
        )
    if not settings.SMSPOP_SENDER_ID:
        raise SmsConfigurationError(
            "Set SMSPOP_SENDER_ID to your SMSPoP-approved sender ID before sending SMS."
        )


def _sms_pop_phone_number(phone_number):
    digits = re.sub(r"\D", "", phone_number)
    if digits.startswith("0"):
        digits = f"263{digits[1:]}"
    elif not digits.startswith("263"):
        digits = f"263{digits}"

    if not re.fullmatch(r"263(?:71|72|77|78|79)\d{7}", digits):
        raise SmsDeliveryError(
            "SMSPoP only supports Zimbabwe Econet and NetOne mobile numbers "
            "(+263 71, 72, 77, 78 or 79)."
        )
    return digits


def _message_context(payment):
    client = payment.client
    context = {
        "name": client.full_name,
        "client_name": client.full_name,
        "phone_number": client.phone_number,
        "account_number": client.account_number,
        "amount": (
            f"{payment.currency} {format(payment.amount_paid, ',.2f')}".strip()
        ),
        "currency": payment.currency,
        "payment_date": payment.payment_date.isoformat(),
        "transaction_reference": payment.transaction_reference,
        "payment_method": payment.payment_method,
    }
    for key, value in payment.additional_fields.items():
        variable = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
        if variable and variable not in context:
            context[variable] = str(value)
    return context


def render_payment_message(payment):
    template = Template(settings.FLEXIPAY_SMS_TEMPLATE)
    try:
        return template.substitute(_message_context(payment))
    except (KeyError, ValueError) as error:
        raise SmsDeliveryError(
            "The SMS template contains a missing or invalid placeholder."
        ) from error


def _provider_error_message(response_body):
    try:
        response_data = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "The provider returned an unreadable error response."
    if isinstance(response_data, dict):
        return str(response_data.get("message") or response_data.get("error") or "")
    return ""


def send_custom_sms(phone_number, message, campaign_name="Flexi Pay test"):
    validate_sms_configuration()
    if not message.strip():
        raise SmsDeliveryError("Enter a message before sending.")
    if len(message) > 2000:
        raise SmsDeliveryError("SMSPoP messages cannot exceed 2,000 characters.")
    if not campaign_name.strip() or len(campaign_name) > 255:
        raise SmsDeliveryError("The SMSPoP campaign name must be 1 to 255 characters.")

    phone_number = _sms_pop_phone_number(phone_number)
    payload = {
        "name": campaign_name,
        "message": message,
        "sender_id": settings.SMSPOP_SENDER_ID,
        "contact_import_method": "manual",
        "manual_contacts": phone_number,
    }
    request = Request(
        SMSPOP_CAMPAIGNS_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.SMSPOP_API_KEY}",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = _provider_error_message(error.read())
        message = f"SMSPoP returned HTTP {error.code}."
        if detail:
            message = f"{message} {detail}"
        raise SmsDeliveryError(message) from error
    except (URLError, TimeoutError) as error:
        raise SmsDeliveryError(f"Could not reach SMSPoP: {error}") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SmsDeliveryError("SMSPoP returned an invalid JSON response.") from error

    if not isinstance(result, dict):
        raise SmsDeliveryError("SMSPoP returned an invalid response.")
    if result.get("success") is not True:
        raise SmsDeliveryError(
            str(result.get("message") or "SMSPoP did not accept the campaign.")
        )
    data = result.get("data")
    contacts = data.get("contacts") if isinstance(data, dict) else None
    if not isinstance(contacts, list) or not contacts:
        raise SmsDeliveryError("SMSPoP returned no recipient status.")
    recipient = contacts[0]
    if not isinstance(recipient, dict):
        raise SmsDeliveryError("SMSPoP returned an invalid recipient status.")
    if str(recipient.get("status", "")).strip().casefold() != "sent":
        raise SmsDeliveryError(
            str(
                recipient.get("reason")
                or recipient.get("status")
                or "SMSPoP did not accept the SMS."
            )
        )

    return SmsResult(
        message=message,
        message_id=str(recipient.get("message_id", "")),
    )


def send_payment_sms(payment):
    message = render_payment_message(payment)
    return send_custom_sms(
        payment.client.phone_number,
        message,
        campaign_name=f"Flexi Pay receipt {payment.pk}",
    )
