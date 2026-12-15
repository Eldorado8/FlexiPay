from django.utils import timezone

from .models import Client, Payment


def record_payment(
    *,
    client_name,
    phone_number,
    account_number="",
    amount_paid,
    currency="",
    payment_date=None,
    transaction_reference="",
    payment_method="",
    sms_consent=None,
    additional_fields=None,
):
    account_number = account_number.strip()
    client_lookup = (
        {"account_number": account_number}
        if account_number
        else {
            "full_name": client_name.strip(),
            "phone_number": phone_number,
            "account_number": "",
        }
    )
    client, _ = Client.objects.get_or_create(
        **client_lookup,
        defaults={
            "full_name": client_name.strip(),
            "phone_number": phone_number,
        },
    )

    changed_fields = []
    if client.full_name != client_name.strip():
        client.full_name = client_name.strip()
        changed_fields.append("full_name")
    if client.phone_number != phone_number:
        client.phone_number = phone_number
        changed_fields.append("phone_number")
    if sms_consent is not None and client.sms_consent != sms_consent:
        client.sms_consent = sms_consent
        client.consent_updated_at = timezone.now()
        changed_fields.extend(["sms_consent", "consent_updated_at"])
    if changed_fields:
        client.save(update_fields=changed_fields)

    payment = Payment.objects.create(
        client=client,
        amount_paid=amount_paid,
        currency=currency,
        payment_date=payment_date or timezone.localdate(),
        transaction_reference=transaction_reference,
        payment_method=payment_method,
        additional_fields=additional_fields or {},
    )
    return client, payment
