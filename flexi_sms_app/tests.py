from datetime import date
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from flexi_pay_sms.settings import _load_env_file
from .csv_import import CSVImportError, parse_csv_upload
from .models import Client, Payment
from .sms import (
    SmsDeliveryError,
    SmsResult,
    render_payment_message,
    send_custom_sms,
    send_payment_sms,
)


class EnvFileTests(TestCase):
    def test_loads_env_values_without_overriding_existing_environment(self):
        variable_name = "FLEXIPAY_TEST_SMSPOP_API_KEY"
        with TemporaryDirectory() as directory, patch.dict(os.environ):
            os.environ.pop(variable_name, None)
            env_path = Path(directory) / ".env"
            env_path.write_text(
                f'{variable_name}="local-test-key" # example\n',
                encoding="utf-8",
            )

            _load_env_file(env_path)

            self.assertEqual(os.environ[variable_name], "local-test-key")

    def test_existing_process_environment_takes_precedence(self):
        variable_name = "FLEXIPAY_TEST_SMSPOP_SENDER_ID"
        with TemporaryDirectory() as directory, patch.dict(os.environ):
            os.environ[variable_name] = "process-value"
            env_path = Path(directory) / ".env"
            env_path.write_text(
                f"{variable_name}=file-value\n",
                encoding="utf-8",
            )

            _load_env_file(env_path)

            self.assertEqual(os.environ[variable_name], "process-value")


class PaymentDashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="operator",
            password="test-password",
        )
        self.client.force_login(self.user)

    def test_dashboard_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('dashboard')}",
        )

    def test_authenticated_dashboard_renders_forms_and_payments(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add a payment")
        self.assertContains(response, "Import a CSV")

    def test_manual_payment_records_client_and_payment(self):
        response = self.client.post(
            reverse("add_payment"),
            {
                "client_name": "Amina Client",
                "phone_number": "+256 700 123 456",
                "account_number": "FP-1001",
                "amount_paid": "25000.00",
                "currency": "ugx",
                "payment_date": "2026-12-08",
                "transaction_reference": "TX-10",
                "payment_method": "Mobile money",
                "sms_consent": "on",
            },
        )
        self.assertRedirects(response, reverse("dashboard"))
        client = Client.objects.get(account_number="FP-1001")
        payment = Payment.objects.get(client=client)
        self.assertEqual(client.phone_number, "+256700123456")
        self.assertTrue(client.sms_consent)
        self.assertEqual(payment.amount_paid, Decimal("25000.00"))
        self.assertEqual(payment.currency, "UGX")
        self.assertEqual(payment.sms_status, Payment.SmsStatus.PENDING)

    def test_csv_import_preserves_unknown_columns(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            (
                "Client Name,Contact Number,Account,Deposit,Branch\n"
                "Amina,+256700123456,FP-1001,25000,Central\n"
            ).encode(),
            content_type="text/csv",
        )
        rows = parse_csv_upload(upload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].additional_fields, {"Branch": "Central"})
        self.assertEqual(rows[0].amount_paid, Decimal("25000"))

    def test_invalid_csv_import_does_not_save_valid_rows(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            (
                "name,phone_number,amount_paid\n"
                "Amina,+256700123456,25000\n"
                "Missing phone,,3000\n"
            ).encode(),
            content_type="text/csv",
        )
        response = self.client.post(reverse("import_csv"), {"file": upload})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertContains(response, "Row 3")

    def test_csv_import_requires_name_phone_and_amount_columns(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            b"name,phone_number\nAmina,+256700123456\n",
            content_type="text/csv",
        )
        with self.assertRaises(CSVImportError):
            parse_csv_upload(upload)

    def test_generic_consent_column_does_not_grant_sms_opt_in(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            (
                "name,phone_number,amount_paid,consent\n"
                "Amina,+256700123456,25000,yes\n"
            ).encode(),
            content_type="text/csv",
        )
        row = parse_csv_upload(upload)[0]
        self.assertIsNone(row.sms_consent)
        self.assertEqual(row.additional_fields, {"consent": "yes"})

    def test_csv_row_with_extra_cells_reports_error(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            b"name,phone_number,amount_paid\nAmina,+256700123456,25000,unexpected\n",
            content_type="text/csv",
        )
        with self.assertRaises(CSVImportError) as error:
            parse_csv_upload(upload)
        self.assertIn("Row 2", error.exception.errors[0])

    def test_import_persists_extra_csv_fields(self):
        upload = SimpleUploadedFile(
            "payments.csv",
            (
                "name,phone_number,account_number,amount_paid,loan_balance\n"
                "Amina,+256700123456,FP-1001,25000,75000\n"
            ).encode(),
            content_type="text/csv",
        )
        response = self.client.post(reverse("import_csv"), {"file": upload})
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(Payment.objects.get().additional_fields, {"loan_balance": "75000"})

    @override_settings(SMSPOP_API_KEY="", SMSPOP_SENDER_ID="")
    def test_sms_without_provider_credentials_stays_pending(self):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+256700123456",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            payment_date=date(2026, 12, 8),
        )
        response = self.client.post(reverse("send_sms", args=[payment.pk]))
        payment.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(payment.sms_status, Payment.SmsStatus.PENDING)

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.views.send_payment_sms")
    def test_sms_sends_only_after_consent_and_records_result(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            account_number="FP-1001",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            currency="UGX",
            payment_date=date(2026, 12, 8),
            transaction_reference="TX-10",
        )
        send_sms_mock.return_value = SmsResult(
            message="Receipt text",
            message_id="provider-message-1",
        )

        response = self.client.post(reverse("send_sms", args=[payment.pk]))

        payment.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(payment.sms_status, Payment.SmsStatus.SENT)
        self.assertEqual(payment.sms_message, "Receipt text")
        self.assertEqual(payment.provider_message_id, "provider-message-1")
        self.assertIsNotNone(payment.sms_sent_at)
        send_sms_mock.assert_called_once_with(payment)

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.views.send_payment_sms")
    def test_sms_send_is_blocked_without_client_consent(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=False,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
        )
        self.client.post(reverse("send_sms", args=[payment.pk]))
        payment.refresh_from_db()
        self.assertEqual(payment.sms_status, Payment.SmsStatus.PENDING)
        send_sms_mock.assert_not_called()

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch(
        "flexi_sms_app.views.send_payment_sms",
        side_effect=SmsDeliveryError("Provider rejected the number."),
    )
    def test_sms_delivery_failure_is_saved_and_reported(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
        )

        response = self.client.post(reverse("send_sms", args=[payment.pk]))

        payment.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(payment.sms_status, Payment.SmsStatus.FAILED)
        self.assertEqual(payment.last_sms_error, "Provider rejected the number.")
        send_sms_mock.assert_called_once()

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.views.send_payment_sms")
    def test_sent_receipt_cannot_be_sent_twice(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            sms_status=Payment.SmsStatus.SENT,
        )
        self.client.post(reverse("send_sms", args=[payment.pk]))
        send_sms_mock.assert_not_called()

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.views.send_payment_sms")
    def test_sent_receipt_can_be_resent_after_explicit_confirmation(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            sms_status=Payment.SmsStatus.SENT,
            provider_message_id="previous-message",
        )
        send_sms_mock.return_value = SmsResult(
            message="Receipt text",
            message_id="resent-message",
        )

        response = self.client.post(
            reverse("send_sms", args=[payment.pk]),
            {"resend": "1"},
            follow=True,
        )

        payment.refresh_from_db()
        self.assertContains(response, "Receipt resent to +263771234567.")
        self.assertEqual(payment.sms_status, Payment.SmsStatus.SENT)
        self.assertEqual(payment.provider_message_id, "resent-message")
        send_sms_mock.assert_called_once_with(payment)

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch(
        "flexi_sms_app.views.send_payment_sms",
        side_effect=SmsDeliveryError("Provider rejected the number."),
    )
    def test_failed_resend_preserves_previous_sent_status(self, send_sms_mock):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=True,
        )
        payment = Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            sms_status=Payment.SmsStatus.SENT,
            provider_message_id="previous-message",
        )

        response = self.client.post(
            reverse("send_sms", args=[payment.pk]),
            {"resend": "1"},
            follow=True,
        )

        payment.refresh_from_db()
        self.assertContains(response, "SMS resend failed: Provider rejected the number.")
        self.assertEqual(payment.sms_status, Payment.SmsStatus.SENT)
        self.assertEqual(payment.provider_message_id, "previous-message")
        self.assertEqual(payment.last_sms_error, "Provider rejected the number.")
        send_sms_mock.assert_called_once_with(payment)

    def test_dashboard_offers_resend_for_sent_receipt(self):
        client = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            sms_consent=True,
        )
        Payment.objects.create(
            client=client,
            amount_paid=Decimal("1000.00"),
            sms_status=Payment.SmsStatus.SENT,
        )

        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "Resend SMS")
        self.assertContains(response, "This receipt was already sent. Resend it?")


class SmsPopClientTests(TestCase):
    def setUp(self):
        self.client_record = Client.objects.create(
            full_name="Amina Client",
            phone_number="+263771234567",
            account_number="FP-1001",
        )
        self.payment = Payment.objects.create(
            client=self.client_record,
            amount_paid=Decimal("1000.00"),
            currency="UGX",
            payment_date=date(2026, 12, 8),
            transaction_reference="TX-10",
            additional_fields={"Branch": "Central"},
        )

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.sms.urlopen")
    def test_custom_sms_sends_supplied_message_and_number(self, urlopen_mock):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"success":true,"data":{"contacts":[{"message_id":12346,"status":"sent"}]}}'
        )
        urlopen_mock.return_value = response

        result = send_custom_sms("+263771234567", "A custom test message")

        request = urlopen_mock.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["name"], "Flexi Pay test")
        self.assertEqual(payload["message"], "A custom test message")
        self.assertEqual(payload["manual_contacts"], "263771234567")
        self.assertEqual(result.message_id, "12346")

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
        FLEXIPAY_SMS_TEMPLATE="Hi $name, received $amount at $branch. Ref $transaction_reference.",
    )
    @patch("flexi_sms_app.sms.urlopen")
    def test_sms_pop_request_uses_token_sender_message_and_zimbabwe_number(self, urlopen_mock):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"success":true,"data":{"contacts":[{"message_id":12345,"status":"sent"}]}}'
        )
        urlopen_mock.return_value = response

        result = send_payment_sms(self.payment)

        request = urlopen_mock.call_args.args[0]
        self.assertEqual(request.full_url, "https://smspop.co.zw/api/campaigns")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")),
            {
                "name": f"Flexi Pay receipt {self.payment.pk}",
                "message": "Hi Amina Client, received UGX 1,000.00 at Central. Ref TX-10.",
                "sender_id": "FlexiPay",
                "contact_import_method": "manual",
                "manual_contacts": "263771234567",
            },
        )
        self.assertEqual(result.message_id, "12345")

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.sms.urlopen")
    def test_sms_pop_rejection_raises_delivery_error(self, urlopen_mock):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"success":true,"data":{"contacts":[{"status":"failed","reason":"Sender not approved"}]}}'
        )
        urlopen_mock.return_value = response

        with self.assertRaisesRegex(SmsDeliveryError, "Sender not approved"):
            send_payment_sms(self.payment)

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    def test_sms_pop_rejects_non_zimbabwe_numbers_without_request(self):
        self.client_record.phone_number = "+256700123456"
        self.client_record.save()

        with patch("flexi_sms_app.sms.urlopen") as urlopen_mock:
            with self.assertRaisesRegex(SmsDeliveryError, "only supports Zimbabwe"):
                send_payment_sms(self.payment)

        urlopen_mock.assert_not_called()

    @override_settings(
        SMSPOP_API_KEY="test-token",
        SMSPOP_SENDER_ID="FlexiPay",
    )
    @patch("flexi_sms_app.sms.urlopen")
    def test_sms_pop_http_error_is_reported_without_request_credentials(self, urlopen_mock):
        urlopen_mock.side_effect = HTTPError(
            "https://smspop.co.zw/api/campaigns",
            401,
            "Unauthorized",
            {},
            BytesIO(b'{"message":"Invalid API token"}'),
        )

        with self.assertRaisesRegex(SmsDeliveryError, "HTTP 401.*Invalid API token"):
            send_payment_sms(self.payment)

    @override_settings(
        FLEXIPAY_SMS_TEMPLATE="Hi $name, received $unknown_field.",
    )
    def test_missing_template_placeholder_is_reported(self):
        with self.assertRaises(SmsDeliveryError):
            render_payment_message(self.payment)
