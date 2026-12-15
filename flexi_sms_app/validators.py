import re

from django.core.exceptions import ValidationError


def normalize_phone_number(value):
    phone_number = re.sub(r"[\s().-]", "", value or "")
    digits = phone_number[1:] if phone_number.startswith("+") else phone_number
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise ValidationError(
            "Enter a phone number with 7 to 15 digits, optionally starting with +."
        )
    return phone_number
