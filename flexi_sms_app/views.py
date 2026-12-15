import csv

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .csv_import import CSVImportError, parse_csv_upload
from .forms import CSVUploadForm, PaymentEntryForm
from .models import Client, Payment
from .services import record_payment
from .sms import (
    SmsConfigurationError,
    SmsDeliveryError,
    send_payment_sms,
    validate_sms_configuration,
)


def _dashboard_context(request, payment_form=None, upload_form=None):
    search = request.GET.get("q", "").strip()
    payments = Payment.objects.select_related("client")
    if search:
        payments = payments.filter(
            Q(client__full_name__icontains=search)
            | Q(client__phone_number__icontains=search)
            | Q(client__account_number__icontains=search)
            | Q(transaction_reference__icontains=search)
        )
    paginator = Paginator(payments, 20)
    page = paginator.get_page(request.GET.get("page"))
    return {
        "payments": page,
        "search": search,
        "client_count": Client.objects.count(),
        "payment_count": Payment.objects.count(),
        "pending_sms_count": Payment.objects.filter(
            sms_status=Payment.SmsStatus.PENDING
        ).count(),
        "sms_ready": bool(
            settings.SMSPOP_API_KEY and settings.SMSPOP_SENDER_ID
        ),
        "payment_form": payment_form or PaymentEntryForm(),
        "upload_form": upload_form or CSVUploadForm(),
    }


@login_required
@require_GET
def dashboard(request):
    return render(
        request,
        "flexi_sms_app/dashboard.html",
        _dashboard_context(request),
    )


@login_required
@require_POST
def add_payment(request):
    form = PaymentEntryForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "flexi_sms_app/dashboard.html",
            _dashboard_context(request, payment_form=form),
        )

    data = form.cleaned_data
    with transaction.atomic():
        record_payment(
            client_name=data["client_name"],
            phone_number=data["phone_number"],
            account_number=data["account_number"],
            amount_paid=data["amount_paid"],
            currency=data["currency"],
            payment_date=data["payment_date"],
            transaction_reference=data["transaction_reference"],
            payment_method=data["payment_method"],
            sms_consent=True if data["sms_consent"] else None,
        )
    messages.success(request, "Payment saved. You can send its receipt SMS from the payments table.")
    return redirect("dashboard")


@login_required
@require_POST
def import_csv(request):
    form = CSVUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return render(
            request,
            "flexi_sms_app/dashboard.html",
            _dashboard_context(request, upload_form=form),
        )

    try:
        imported_rows = parse_csv_upload(form.cleaned_data["file"])
    except CSVImportError as error:
        shown_errors = error.errors[:8]
        if len(error.errors) > len(shown_errors):
            shown_errors.append(f"And {len(error.errors) - len(shown_errors)} more error(s).")
        for item in shown_errors:
            messages.error(request, item)
        return render(
            request,
            "flexi_sms_app/dashboard.html",
            _dashboard_context(request),
        )

    with transaction.atomic():
        for row in imported_rows:
            record_payment(
                client_name=row.client_name,
                phone_number=row.phone_number,
                account_number=row.account_number,
                amount_paid=row.amount_paid,
                currency=row.currency,
                payment_date=row.payment_date,
                transaction_reference=row.transaction_reference,
                payment_method=row.payment_method,
                sms_consent=row.sms_consent,
                additional_fields=row.additional_fields,
            )
    messages.success(request, f"Imported {len(imported_rows)} payment record(s).")
    return redirect("dashboard")


@login_required
@require_POST
def send_sms(request, payment_id):
    payment = get_object_or_404(
        Payment.objects.select_related("client"),
        pk=payment_id,
    )
    is_resend = request.POST.get("resend") == "1"
    if not payment.client.sms_consent:
        messages.error(
            request,
            "SMS not sent: record the client's consent before sending a payment notification.",
        )
        return redirect("dashboard")
    if payment.sms_status == Payment.SmsStatus.SENT and not is_resend:
        messages.warning(request, "This payment receipt was already sent; no duplicate was sent.")
        return redirect("dashboard")

    try:
        validate_sms_configuration()
    except SmsConfigurationError as error:
        messages.error(request, str(error))
        return redirect("dashboard")

    eligible_statuses = (
        [Payment.SmsStatus.SENT]
        if is_resend
        else [Payment.SmsStatus.PENDING, Payment.SmsStatus.FAILED]
    )
    claimed = Payment.objects.filter(
        pk=payment.pk,
        sms_status__in=eligible_statuses,
    ).update(sms_status=Payment.SmsStatus.SENDING, last_sms_error="")
    if not claimed:
        messages.warning(request, "This SMS is already being processed.")
        return redirect("dashboard")

    try:
        result = send_payment_sms(payment)
    except SmsDeliveryError as error:
        Payment.objects.filter(pk=payment.pk).update(
            sms_status=(
                Payment.SmsStatus.SENT
                if is_resend
                else Payment.SmsStatus.FAILED
            ),
            last_sms_error=str(error)[:500],
        )
        if is_resend:
            messages.error(request, f"SMS resend failed: {error}")
        else:
            messages.error(request, f"SMS was not sent: {error}")
        return redirect("dashboard")

    Payment.objects.filter(pk=payment.pk).update(
        sms_status=Payment.SmsStatus.SENT,
        sms_message=result.message,
        provider_message_id=result.message_id,
        sms_sent_at=timezone.now(),
        last_sms_error="",
    )
    if is_resend:
        messages.success(request, f"Receipt resent to {payment.client.phone_number}.")
    else:
        messages.success(request, f"SMS sent to {payment.client.phone_number}.")
    return redirect("dashboard")


@login_required
@require_GET
def csv_template(_request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="flexipay-payments-template.csv"'
    writer = csv.writer(response)
    writer.writerow(
        [
            "name",
            "phone_number",
            "account_number",
            "amount_paid",
            "currency",
            "payment_date",
            "transaction_reference",
            "payment_method",
            "sms_consent",
        ]
    )
    return response
