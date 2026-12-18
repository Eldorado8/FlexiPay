import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import csv
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import MagicMock, patch

from flexipay_kivy.csv_import import CSV_TEMPLATE_HEADERS, CsvImportError, parse_csv
from flexipay_kivy.updater import (
    INSTALLER_ASSET_NAME,
    ReleaseUpdate,
    UpdateError,
    download_installer,
    find_latest_update,
)
from flexipay_kivy.sms_pop import (
    SmsPopConfig,
    SmsPopConfigurationError,
    SmsPopError,
    load_saved_sms_pop_credentials,
    format_phone_number_for_display,
    load_sms_pop_config,
    normalize_zimbabwe_number,
    render_receipt,
    save_sms_pop_credentials,
    send_message,
)
from flexipay_kivy.storage import (
    AuthenticationError,
    FlexiStore,
    InvalidCredentials,
    NotAuthenticatedError,
    UsernameTaken,
)


class ReleaseUpdateTests(unittest.TestCase):
    class Response(BytesIO):
        def __init__(self, content, headers=None):
            super().__init__(content)
            self.headers = headers or {}

    @staticmethod
    def release_payload(version, installer, *, digest=None):
        data = {
            "tag_name": f"v{version}",
            "html_url": (
                "https://github.com/Eldorado8/FlexiPay/releases/tag/"
                f"v{version}"
            ),
            "body": "Release notes",
            "assets": [],
        }
        if installer:
            data["assets"].append(
                {
                    "name": INSTALLER_ASSET_NAME,
                    "browser_download_url": (
                        f"https://github.com/Eldorado8/FlexiPay/releases/download/"
                        f"v{version}/{INSTALLER_ASSET_NAME}"
                    ),
                    "digest": digest,
                    "size": installer,
                }
            )
        return json.dumps(data).encode("utf-8")

    def test_release_check_returns_none_when_current_version_is_latest(self):
        response = self.Response(self.release_payload("1.2.0", None))
        update = find_latest_update("1.2.0", opener=lambda *_args, **_kwargs: response)
        self.assertIsNone(update)

    def test_release_check_requires_github_digest_and_installer(self):
        response = self.Response(self.release_payload("1.2.0", 10, digest=None))
        with self.assertRaisesRegex(UpdateError, "SHA-256 digest"):
            find_latest_update("1.0.0", opener=lambda *_args, **_kwargs: response)

    def test_release_installer_download_succeeds_after_digest_verification(self):
        payload = b"verified installer bytes"
        response = self.Response(
            self.release_payload(
                "1.2.0",
                len(payload),
                digest="sha256:" + hashlib.sha256(payload).hexdigest(),
            )
        )
        update = find_latest_update(
            "1.0.0",
            opener=lambda *_args, **_kwargs: response,
        )
        self.assertEqual(update.version, "1.2.0")

        with tempfile.TemporaryDirectory() as directory:
            installer_response = self.Response(
                payload,
                {"Content-Length": str(len(payload))},
            )
            path = download_installer(
                update,
                directory,
                opener=lambda *_args, **_kwargs: installer_response,
            )
            self.assertEqual(path.read_bytes(), payload)

    def test_installer_download_verifies_digest_and_removes_bad_partial(self):
        payload = b"installer bytes"
        update = ReleaseUpdate(
            tag_name="v1.2.0",
            version="1.2.0",
            html_url="https://github.com/Eldorado8/FlexiPay/releases/tag/v1.2.0",
            notes="",
            download_url=(
                "https://github.com/Eldorado8/FlexiPay/releases/download/"
                f"v1.2.0/{INSTALLER_ASSET_NAME}"
            ),
            sha256=hashlib.sha256(b"different installer").hexdigest(),
            size=len(payload),
        )
        with tempfile.TemporaryDirectory() as directory:
            response = self.Response(payload, {"Content-Length": str(len(payload))})
            with self.assertRaisesRegex(UpdateError, "SHA-256"):
                download_installer(
                    update,
                    directory,
                    opener=lambda *_args, **_kwargs: response,
                )
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_release_installer_url_must_be_https_github(self):
        payload = json.loads(
            self.release_payload("1.2.0", 10, digest="sha256:" + "a" * 64)
        )
        payload["assets"][0]["browser_download_url"] = "https://example.com/installer.exe"
        response = self.Response(json.dumps(payload).encode("utf-8"))
        with self.assertRaisesRegex(UpdateError, "trusted GitHub URL"):
            find_latest_update("1.0.0", opener=lambda *_args, **_kwargs: response)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = FlexiStore(Path(self.tempdir.name) / "test.sqlite3")
        self.store.create_user("testuser", "test-password-123")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_records_payment_and_starts_pending_without_consent(self):
        payment_id = self.store.record_payment(
            {
                "client_name": "Amina Client",
                "phone_number": "+263771234567",
                "account_number": "",
                "amount_paid": "1000.00",
                "currency": "USD",
                "payment_date": "2026-12-11",
                "transaction_reference": "TX-10",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        payment = self.store.get_payment(payment_id)
        self.assertEqual(payment["sms_status"], "pending")
        self.assertFalse(payment["sms_consent"])
        self.assertFalse(self.store.claim_sms(payment_id))

    def test_select_all_payment_ids_respects_account_search_and_status(self):
        first_id = self.store.record_payment(
            {
                "client_name": "Amina Client",
                "phone_number": "+263771234567",
                "account_number": "AMINA-1",
                "amount_paid": "100.00",
                "payment_date": "2026-12-11",
                "transaction_reference": "FIRST",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        self.store.record_payment(
            {
                "client_name": "Brian Client",
                "phone_number": "+263771234568",
                "account_number": "BRIAN-1",
                "amount_paid": "200.00",
                "payment_date": "2026-12-11",
                "transaction_reference": "SECOND",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        self.assertEqual(
            self.store.list_payment_ids(search="amina", status_filter="pending"),
            [first_id],
        )

    def test_delete_payments_is_account_scoped_and_keeps_contact(self):
        payment_id = self.store.record_payment(
            {
                "client_name": "Amina Client",
                "phone_number": "+263771234567",
                "account_number": "AMINA-1",
                "amount_paid": "100.00",
                "payment_date": "2026-12-11",
                "transaction_reference": "FIRST",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        self.store.logout()
        self.store.create_user("seconduser", "second-password-123")
        self.assertEqual(self.store.delete_payments([payment_id]), 0)
        self.store.logout()
        self.store.authenticate("testuser", "test-password-123")
        self.assertEqual(self.store.delete_payments([payment_id]), 1)
        self.assertEqual(self.store.counts()["payments"], 0)
        self.assertEqual(self.store.count_clients("amina"), 1)

    def test_named_batch_persists_exact_messages_and_contacts_after_payment_delete(self):
        record = {
            "client_name": "Batch Client",
            "phone_number": "+263771234567",
            "account_number": "BATCH-1",
            "amount_paid": "25.00",
            "payment_date": "2026-12-11",
            "transaction_reference": "BATCH-TX",
            "payment_method": "",
            "sms_consent": True,
            "additional_fields": {},
        }
        batch_id = self.store.create_named_sms_batch(
            "December reminders",
            "Hi $name, your balance is $amount.",
            [record],
            ["Hi Batch Client, your balance is USD 25.00."],
        )
        saved = self.store.get_named_sms_batch(batch_id)
        self.assertEqual(saved["batch_name"], "December reminders")
        self.assertEqual(
            saved["items"][0]["message"],
            "Hi Batch Client, your balance is USD 25.00.",
        )
        self.assertTrue(saved["items"][0]["current_sms_consent"])
        self.assertEqual(self.store.count_clients("Batch Client"), 1)
        self.assertEqual(
            self.store.list_clients("batch")[0]["full_name"],
            "Batch Client",
        )
        export_path = Path(self.tempdir.name) / "account.sql"
        self.store.export_account_sql(export_path)
        exported_sql = export_path.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE named_sms_batches", exported_sql)
        self.assertIn("Hi Batch Client, your balance is USD 25.00.", exported_sql)

        self.assertEqual(
            self.store.delete_payments([saved["items"][0]["source_payment_id"]]),
            1,
        )
        saved_after_delete = self.store.get_named_sms_batch(batch_id)
        self.assertEqual(saved_after_delete["items"][0]["phone_number"], "+263771234567")
        self.assertEqual(
            saved_after_delete["items"][0]["message"],
            "Hi Batch Client, your balance is USD 25.00.",
        )
        self.assertTrue(self.store.delete_named_sms_batch(batch_id))
        self.assertIsNone(self.store.get_named_sms_batch(batch_id))

    def test_saved_batch_cannot_be_deleted_or_resent_without_current_consent(self):
        record = {
            "client_name": "Consent Client",
            "phone_number": "+263771234567",
            "account_number": "CONSENT-1",
            "amount_paid": "25.00",
            "payment_date": "2026-12-11",
            "transaction_reference": "CONSENT-TX",
            "payment_method": "",
            "sms_consent": True,
            "additional_fields": {},
        }
        batch_id = self.store.create_named_sms_batch(
            "Consent reminders",
            "Hi $name.",
            [record],
            ["Hi Consent Client."],
        )
        item = self.store.get_named_sms_batch(batch_id)["items"][0]
        self.assertTrue(self.store.claim_named_sms_batch_item(batch_id, item["id"]))
        self.assertFalse(self.store.delete_named_sms_batch(batch_id))
        self.assertTrue(
            self.store.update_named_sms_batch_item(
                batch_id,
                item["id"],
                status="pending",
            )
        )
        self.store.save_consent(item["client_id"], False)
        self.assertFalse(self.store.claim_named_sms_batch_item(batch_id, item["id"]))
        self.assertEqual(
            self.store.get_named_sms_batch(batch_id)["items"][0]["message"],
            "Hi Consent Client.",
        )

    def test_resend_failure_preserves_sent_receipt(self):
        payment_id = self.store.record_payment(
            {
                "client_name": "Amina Client",
                "phone_number": "+263771234567",
                "account_number": "",
                "amount_paid": "1000.00",
                "currency": "",
                "payment_date": "2026-12-11",
                "transaction_reference": "",
                "payment_method": "",
                "sms_consent": True,
                "additional_fields": {},
            }
        )
        self.assertTrue(self.store.claim_sms(payment_id))
        self.store.complete_sms(payment_id, "First receipt", "message-1")
        self.assertTrue(self.store.claim_sms(payment_id, resend=True))
        self.store.fail_sms(payment_id, "Provider rejected request", resend=True)
        payment = self.store.get_payment(payment_id)
        self.assertEqual(payment["sms_status"], "sent")
        self.assertEqual(payment["provider_message_id"], "message-1")
        self.assertEqual(payment["last_sms_error"], "Provider rejected request")

    def test_password_is_hashed_and_login_is_required_for_records(self):
        with self.store.connect() as connection:
            user = connection.execute(
                "SELECT password_salt, password_hash FROM app_users WHERE username = ?",
                ("testuser",),
            ).fetchone()
        self.assertNotEqual(user["password_hash"], b"test-password-123")
        self.assertNotEqual(user["password_salt"], user["password_hash"])

        self.store.logout()
        with self.assertRaises(NotAuthenticatedError):
            self.store.counts()
        with self.assertRaises(InvalidCredentials):
            self.store.authenticate("testuser", "wrong-password")
        authenticated = self.store.authenticate("TESTUSER", "test-password-123")
        self.assertEqual(authenticated["username"], "testuser")
        self.assertEqual(self.store.counts()["payments"], 0)

    def test_payment_records_are_isolated_between_users(self):
        first_record = {
            "client_name": "First account client",
            "phone_number": "+263771234567",
            "account_number": "SAME-ACCOUNT",
            "amount_paid": "100.00",
            "currency": "USD",
            "payment_date": "2026-12-11",
            "transaction_reference": "FIRST",
            "payment_method": "",
            "sms_consent": False,
            "additional_fields": {},
        }
        first_payment_id = self.store.record_payment(first_record)

        self.store.logout()
        self.store.create_user("seconduser", "second-password-123")
        self.assertEqual(self.store.counts(), {
            "clients": 0,
            "payments": 0,
            "pending": 0,
        })
        second_record = {
            **first_record,
            "client_name": "Second account client",
            "transaction_reference": "SECOND",
        }
        self.store.record_payment(second_record)
        self.assertEqual(self.store.counts()["payments"], 1)
        self.assertIsNone(self.store.get_payment(first_payment_id))

        self.store.logout()
        self.store.authenticate("testuser", "test-password-123")
        visible = self.store.list_payments()
        self.assertEqual([item["transaction_reference"] for item in visible], ["FIRST"])

    def test_first_signup_claims_legacy_records(self):
        database_path = Path(self.tempdir.name) / "legacy.sqlite3"
        connection = sqlite3.connect(database_path)
        try:
            connection.executescript(
                """
                CREATE TABLE clients (
                    id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    account_number TEXT NOT NULL DEFAULT '',
                    sms_consent INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX unique_nonempty_account
                    ON clients(account_number) WHERE account_number <> '';
                CREATE TABLE payments (
                    id INTEGER PRIMARY KEY,
                    client_id INTEGER NOT NULL REFERENCES clients(id),
                    amount_paid TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT '',
                    payment_date TEXT NOT NULL,
                    transaction_reference TEXT NOT NULL DEFAULT '',
                    payment_method TEXT NOT NULL DEFAULT '',
                    additional_fields TEXT NOT NULL DEFAULT '{}',
                    sms_status TEXT NOT NULL DEFAULT 'pending',
                    sms_message TEXT NOT NULL DEFAULT '',
                    provider_message_id TEXT NOT NULL DEFAULT '',
                    last_sms_error TEXT NOT NULL DEFAULT '',
                    sms_sent_at TEXT,
                    created_at TEXT NOT NULL
                );
                INSERT INTO clients
                    (id, full_name, phone_number, account_number, created_at)
                VALUES (1, 'Legacy client', '+263771234567', 'OLD-1', '2026-12-10');
                INSERT INTO payments
                    (id, client_id, amount_paid, currency, payment_date, created_at)
                VALUES (1, 1, '25.00', 'USD', '2026-12-10', '2026-12-10');
                """
            )
        finally:
            connection.close()

        migrated_store = FlexiStore(database_path)
        migrated_store.create_user("legacyuser", "legacy-password-123")
        self.assertEqual(migrated_store.counts()["payments"], 1)
        self.assertEqual(
            migrated_store.list_payments()[0]["full_name"],
            "Legacy client",
        )

    def test_signup_validation_and_duplicate_username(self):
        with self.assertRaises(AuthenticationError):
            self.store.create_user("ab", "test-password-123")
        with self.assertRaises(AuthenticationError):
            self.store.create_user("another", "short")
        with self.assertRaises(UsernameTaken):
            self.store.create_user("TESTUSER", "another-password-123")

    def test_remembered_session_restores_account_and_expires(self):
        token = "opaque-test-session-token"
        expiry = datetime.now(timezone.utc) + timedelta(hours=24)
        self.store.remember_current_user(token, expiry)
        self.store.logout()

        restored = self.store.authenticate_remembered_session(token)
        self.assertEqual(restored["username"], "testuser")
        self.assertEqual(self.store.counts()["payments"], 0)

        self.store.logout()
        expired = self.store.authenticate_remembered_session(
            token,
            now=expiry + timedelta(seconds=1),
        )
        self.assertIsNone(expired)
        self.assertFalse(self.store.is_authenticated)

    def test_remembered_session_can_be_revoked(self):
        token = "revoked-test-session-token"
        self.store.remember_current_user(
            token,
            datetime.now(timezone.utc) + timedelta(hours=24),
        )
        self.store.revoke_remembered_session(token)
        self.store.logout()
        self.assertIsNone(self.store.authenticate_remembered_session(token))

    def test_account_exports_exclude_other_accounts_and_credentials(self):
        def add_payment(name, reference):
            self.store.record_payment(
                {
                    "client_name": name,
                    "phone_number": "+263771234567",
                    "account_number": "",
                    "amount_paid": "100.00",
                    "currency": "USD",
                    "payment_date": "2026-12-11",
                    "transaction_reference": reference,
                    "payment_method": "",
                    "sms_consent": False,
                    "additional_fields": {},
                }
            )

        add_payment("Primary O'Neil", "FIRST")
        self.store.logout()
        self.store.create_user("seconduser", "second-password-123")
        add_payment("Other account client", "SECOND")
        self.store.logout()
        self.store.authenticate("testuser", "test-password-123")

        csv_path = Path(self.tempdir.name) / "account.csv"
        sql_path = Path(self.tempdir.name) / "account.sql"
        self.store.export_account_csv(csv_path)
        self.store.export_account_sql(sql_path)

        with csv_path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([row["client_name"] for row in rows], ["Primary O'Neil"])

        script = sql_path.read_text(encoding="utf-8")
        self.assertIn("Primary O''Neil", script)
        self.assertNotIn("Other account client", script)
        self.assertNotIn("password_hash", script)

        imported_path = Path(self.tempdir.name) / "imported.sqlitedb"
        connection = sqlite3.connect(imported_path)
        try:
            connection.executescript(script)
            exported = connection.execute(
                "SELECT full_name FROM clients"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(exported, [("Primary O'Neil",)])

    def test_new_payment_records_are_always_usd(self):
        payment_id = self.store.record_payment(
            {
                "client_name": "Currency client",
                "phone_number": "+263771234567",
                "account_number": "",
                "amount_paid": "40.00",
                "currency": "ZWL",
                "payment_date": "2026-12-11",
                "transaction_reference": "",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        self.assertEqual(self.store.get_payment(payment_id)["currency"], "USD")

    def test_existing_non_usd_payment_currency_is_preserved(self):
        payment_id = self.store.record_payment(
            {
                "client_name": "Historical client",
                "phone_number": "+263771234567",
                "account_number": "",
                "amount_paid": "40.00",
                "currency": "USD",
                "payment_date": "2026-12-11",
                "transaction_reference": "",
                "payment_method": "",
                "sms_consent": False,
                "additional_fields": {},
            }
        )
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE payments SET currency = 'ZWL' WHERE id = ?",
                (payment_id,),
            )

        self.store.initialize()

        self.assertEqual(self.store.get_payment(payment_id)["currency"], "ZWL")


class CsvImportTests(unittest.TestCase):
    def test_csv_template_does_not_include_currency_column(self):
        self.assertNotIn("currency", CSV_TEMPLATE_HEADERS)

    def test_csv_rows_include_consent_and_extra_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payments.csv"
            path.write_text(
                "name,phone_number,amount_paid,sms_consent,branch\n"
                "Amina,+263771234567,25000,yes,Harare\n",
                encoding="utf-8",
            )
            records = parse_csv(path)
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["sms_consent"])
        self.assertEqual(records[0]["additional_fields"], {"branch": "Harare"})
        self.assertEqual(records[0]["currency"], "USD")

    def test_invalid_csv_does_not_return_partial_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payments.csv"
            path.write_text(
                "name,phone_number,amount_paid\n"
                "Amina,+263771234567,25000\n"
                "Missing phone,,3000\n",
                encoding="utf-8",
            )
            with self.assertRaises(CsvImportError):
                parse_csv(path)

    def test_contact_number_column_is_imported_and_legacy_currency_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payments.csv"
            path.write_text(
                "name,contact_number,amount_paid,currency\n"
                "Amina,0771234567,250,ZWL\n",
                encoding="utf-8",
            )
            records = parse_csv(path)
        self.assertEqual(records[0]["phone_number"], "0771234567")
        self.assertEqual(records[0]["currency"], "USD")


class ConfigurationTests(unittest.TestCase):
    def test_reads_api_values_from_local_env_without_printing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                'SMSPOP_API_KEY="test-token"\nSMSPOP_SENDER_ID=FLEXIPAY\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ):
                os.environ.pop("SMSPOP_API_KEY", None)
                os.environ.pop("SMSPOP_SENDER_ID", None)
                config = load_sms_pop_config(env_path)
        self.assertEqual(config.api_key, "test-token")
        self.assertEqual(config.sender_id, "FLEXIPAY")

    def test_missing_sender_id_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text("SMSPOP_API_KEY=test-token\n", encoding="utf-8")
            with patch.dict(os.environ):
                os.environ.pop("SMSPOP_API_KEY", None)
                os.environ.pop("SMSPOP_SENDER_ID", None)
                with self.assertRaisesRegex(SmsPopConfigurationError, "SMSPOP_SENDER_ID"):
                    load_sms_pop_config(env_path)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI is required")
    def test_gui_credentials_are_encrypted_and_override_environment_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / "settings.env"
            env_path.write_text(
                "SMSPOP_API_KEY=environment-key\nSMSPOP_SENDER_ID=ENVAPP\n",
                encoding="utf-8",
            )
            credentials_path = Path(directory) / "sms_pop_credentials.dpapi"
            saved = save_sms_pop_credentials(
                credentials_path,
                "gui-key-for-test",
                "GUIAPP",
            )
            encrypted_contents = credentials_path.read_bytes()
            with patch.dict(os.environ):
                os.environ.pop("SMSPOP_API_KEY", None)
                os.environ.pop("SMSPOP_SENDER_ID", None)
                loaded = load_sms_pop_config(
                    env_path,
                    credentials_path=credentials_path,
                )
            self.assertEqual(saved, loaded)
            self.assertEqual(
                load_saved_sms_pop_credentials(credentials_path),
                saved,
            )
            self.assertNotIn(b"gui-key-for-test", encrypted_contents)
            self.assertNotIn(b"GUIAPP", encrypted_contents)

    def test_invalid_gui_sender_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SmsPopConfigurationError, "3 to 11"):
                save_sms_pop_credentials(
                    Path(directory) / "credentials.dpapi",
                    "test-key",
                    "not valid",
                )


class SmsPopTests(unittest.TestCase):
    def test_zimbabwe_phone_formats_are_normalized(self):
        self.assertEqual(normalize_zimbabwe_number("077 123 4567"), "263771234567")
        self.assertEqual(normalize_zimbabwe_number("+263 78 123 4567"), "263781234567")

    def test_phone_display_adds_zimbabwe_prefix_without_changing_other_countries(self):
        self.assertEqual(
            format_phone_number_for_display("077 123 4567"),
            "+263771234567",
        )
        self.assertEqual(
            format_phone_number_for_display("+263 78 123 4567"),
            "+263781234567",
        )
        self.assertEqual(
            format_phone_number_for_display("+256700123456"),
            "+256700123456",
        )

    def test_non_zimbabwe_phone_is_rejected(self):
        with self.assertRaisesRegex(SmsPopError, "Zimbabwe"):
            normalize_zimbabwe_number("+256700123456")

    @patch("flexipay_kivy.sms_pop.urlopen")
    def test_sms_request_uses_bearer_auth_and_custom_message(self, urlopen_mock):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"success":true,"data":{"contacts":[{"message_id":456,"status":"sent"}]}}'
        )
        urlopen_mock.return_value = response
        config = SmsPopConfig(api_key="private-test-token", sender_id="FLEXIPAY")

        result = send_message(
            config,
            "0771234567",
            "Your payment was received.",
            "Flexi Pay test",
        )

        request = urlopen_mock.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer private-test-token")
        self.assertEqual(
            json.loads(request.data.decode("utf-8"))["manual_contacts"],
            "263771234567",
        )
        self.assertEqual(result.message_id, "456")

    def test_receipt_template_fills_payment_values(self):
        payment = {
            "full_name": "Amina",
            "phone_number": "+263771234567",
            "account_number": "A-1",
            "amount_paid": "250.00",
            "currency": "USD",
            "payment_date": "2026-12-11",
            "transaction_reference": "TX-10",
            "payment_method": "Cash",
            "additional_fields": {},
        }
        message = render_receipt(
            payment,
            "Hi $name, received $amount. Ref $transaction_reference.",
        )
        self.assertEqual(message, "Hi Amina, received USD 250.00. Ref TX-10.")

        payment["currency"] = ""
        self.assertEqual(render_receipt(payment, "$amount"), "USD 250.00")


if __name__ == "__main__":
    unittest.main()
