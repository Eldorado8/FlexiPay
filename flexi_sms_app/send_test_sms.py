"""Interactively send one confirmed SMSPoP test message."""

import os
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "flexi_pay_sms.settings")

import django

django.setup()

from flexi_sms_app.sms import (
    SmsConfigurationError,
    SmsDeliveryError,
    send_custom_sms,
    validate_sms_configuration,
)


def main():
    try:
        validate_sms_configuration()
    except SmsConfigurationError as error:
        print(error)
        return 1

    phone_number = input("Recipient Zimbabwe mobile number: ").strip()
    message = input("Message to send: ")
    consent = input(
        "Has this recipient agreed to receive this test SMS? Type YES to continue: "
    ).strip()
    if consent != "YES":
        print("Cancelled. Recipient consent is required.")
        return 1

    print("\nThis sends a real SMSPoP message and may use account credits.")
    print(f"Recipient: {phone_number}")
    print(f"Message: {message}")
    if input("Type SEND to confirm the real SMS: ").strip() != "SEND":
        print("Cancelled. No SMS was sent.")
        return 1

    try:
        result = send_custom_sms(phone_number, message)
    except (SmsConfigurationError, SmsDeliveryError) as error:
        print(f"SMS was not accepted: {error}")
        return 1

    print(
        "SMSPoP accepted the message. "
        f"Message ID: {result.message_id or 'not provided'}. "
        "Acceptance does not confirm handset delivery."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
