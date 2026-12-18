import csv
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


PASSWORD_HASH_ITERATIONS = 600_000
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{3,40}$")


class AuthenticationError(ValueError):
    pass


class InvalidCredentials(AuthenticationError):
    pass


class UsernameTaken(AuthenticationError):
    pass


class NotAuthenticatedError(RuntimeError):
    pass


def app_data_directory():
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
    directory = base / "FlexiPayKivy"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class FlexiStore:
    def __init__(self, database_path=None):
        self.database_path = Path(database_path or app_data_directory() / "flexipay.sqlite3")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._active_user_id = None
        self.initialize()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS remembered_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clients (
                    id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    account_number TEXT NOT NULL DEFAULT '',
                    sms_consent INTEGER NOT NULL DEFAULT 0,
                    consent_updated_at TEXT,
                    created_at TEXT NOT NULL,
                    owner_user_id INTEGER REFERENCES app_users(id)
                );
                CREATE TABLE IF NOT EXISTS payments (
                    id INTEGER PRIMARY KEY,
                    client_id INTEGER NOT NULL REFERENCES clients(id),
                    amount_paid TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    payment_date TEXT NOT NULL,
                    transaction_reference TEXT NOT NULL DEFAULT '',
                    payment_method TEXT NOT NULL DEFAULT '',
                    additional_fields TEXT NOT NULL DEFAULT '{}',
                    sms_status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (sms_status IN ('pending', 'sending', 'sent', 'failed')),
                    sms_message TEXT NOT NULL DEFAULT '',
                    provider_message_id TEXT NOT NULL DEFAULT '',
                    last_sms_error TEXT NOT NULL DEFAULT '',
                    sms_sent_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS batch_campaigns (
                    id INTEGER PRIMARY KEY,
                    owner_user_id INTEGER NOT NULL REFERENCES app_users(id),
                    campaign_name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    message_template TEXT NOT NULL DEFAULT '',
                    eligible_count INTEGER NOT NULL DEFAULT 0,
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    skipped_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_sms_batches (
                    id INTEGER PRIMARY KEY,
                    owner_user_id INTEGER NOT NULL REFERENCES app_users(id)
                        ON DELETE CASCADE,
                    batch_name TEXT NOT NULL,
                    message_template TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_sms_batch_items (
                    id INTEGER PRIMARY KEY,
                    batch_id INTEGER NOT NULL REFERENCES named_sms_batches(id)
                        ON DELETE CASCADE,
                    client_id INTEGER NOT NULL REFERENCES clients(id),
                    source_payment_id INTEGER NOT NULL,
                    full_name TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    account_number TEXT NOT NULL DEFAULT '',
                    amount_paid TEXT NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    payment_date TEXT NOT NULL,
                    transaction_reference TEXT NOT NULL DEFAULT '',
                    payment_method TEXT NOT NULL DEFAULT '',
                    additional_fields TEXT NOT NULL DEFAULT '{}',
                    sms_consent INTEGER NOT NULL DEFAULT 0,
                    message TEXT NOT NULL,
                    sms_status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (sms_status IN ('pending', 'sending', 'sent', 'failed')),
                    provider_message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    sms_sent_at TEXT
                );
                CREATE INDEX IF NOT EXISTS payments_created_at
                    ON payments(created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS batch_campaigns_owner_created
                    ON batch_campaigns(owner_user_id, created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS named_sms_batches_owner_created
                    ON named_sms_batches(owner_user_id, created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS named_sms_batch_items_batch
                    ON named_sms_batch_items(batch_id, id);
                """
            )
            client_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(clients)")
            }
            if "owner_user_id" not in client_columns:
                connection.execute(
                    "ALTER TABLE clients ADD COLUMN owner_user_id "
                    "INTEGER REFERENCES app_users(id)"
                )
            if "consent_updated_at" not in client_columns:
                connection.execute(
                    "ALTER TABLE clients ADD COLUMN consent_updated_at TEXT"
                )
            connection.execute("DROP INDEX IF EXISTS unique_nonempty_account")
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS unique_nonempty_account_per_user
                    ON clients(owner_user_id, account_number)
                    WHERE account_number <> ''
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS clients_owner_user "
                "ON clients(owner_user_id, id)"
            )

    @property
    def is_authenticated(self):
        return self._active_user_id is not None

    def has_users(self):
        with self.connect() as connection:
            return connection.execute(
                "SELECT EXISTS(SELECT 1 FROM app_users)"
            ).fetchone()[0] == 1

    def create_user(self, username, password):
        username = username.strip() if isinstance(username, str) else ""
        if not USERNAME_PATTERN.fullmatch(username):
            raise AuthenticationError(
                "Username must be 3-40 characters using letters, numbers, '.', '_' or '-'."
            )
        if not isinstance(password, str) or not 10 <= len(password) <= 128:
            raise AuthenticationError(
                "Password must be between 10 and 128 characters."
            )

        salt = secrets.token_bytes(16)
        password_hash = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            PASSWORD_HASH_ITERATIONS,
        )
        try:
            with self.connect() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO app_users
                        (username, password_salt, password_hash, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        username,
                        salt,
                        password_hash,
                        datetime.now().astimezone().isoformat(timespec="seconds"),
                    ),
                )
                user_id = cursor.lastrowid
                connection.execute(
                    "UPDATE clients SET owner_user_id = ? "
                    "WHERE owner_user_id IS NULL",
                    (user_id,),
                )
        except sqlite3.IntegrityError as error:
            if "app_users.username" in str(error):
                raise UsernameTaken("That username is already registered.") from error
            raise

        self._active_user_id = user_id
        return {"id": user_id, "username": username}

    def authenticate(self, username, password):
        username = username.strip() if isinstance(username, str) else ""
        with self.connect() as connection:
            user = connection.execute(
                """
                SELECT id, username, password_salt, password_hash
                FROM app_users WHERE username = ?
                """,
                (username,),
            ).fetchone()
        if user is None or not isinstance(password, str):
            raise InvalidCredentials("Incorrect username or password.")
        password_hash = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            user["password_salt"],
            PASSWORD_HASH_ITERATIONS,
        )
        if not hmac.compare_digest(password_hash, user["password_hash"]):
            raise InvalidCredentials("Incorrect username or password.")
        self._active_user_id = user["id"]
        return {"id": user["id"], "username": user["username"]}

    @staticmethod
    def _remembered_token_hash(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def remember_current_user(self, token, expires_at):
        user_id = self._require_active_user()
        if not isinstance(token, str) or not token:
            raise ValueError("A remembered-session token is required.")
        if not isinstance(expires_at, datetime) or expires_at.tzinfo is None:
            raise ValueError("The remembered-session expiry must include a timezone.")

        with self.connect() as connection:
            connection.execute(
                "DELETE FROM remembered_sessions WHERE user_id = ?",
                (user_id,),
            )
            connection.execute(
                """
                INSERT INTO remembered_sessions (token_hash, user_id, expires_at)
                VALUES (?, ?, ?)
                """,
                (
                    self._remembered_token_hash(token),
                    user_id,
                    expires_at.astimezone(timezone.utc).isoformat(timespec="seconds"),
                ),
            )

    def authenticate_remembered_session(self, token, *, now=None):
        if not isinstance(token, str) or not token:
            return None
        token_hash = self._remembered_token_hash(token)
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT s.user_id, s.expires_at, u.username
                FROM remembered_sessions s
                JOIN app_users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if row is None:
                return None

            try:
                expires_at = datetime.fromisoformat(row["expires_at"])
            except ValueError:
                expires_at = None
            current_time = now or datetime.now(timezone.utc)
            if expires_at is not None and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if current_time.tzinfo is None:
                current_time = current_time.replace(tzinfo=timezone.utc)
            if expires_at is None or expires_at <= current_time:
                connection.execute(
                    "DELETE FROM remembered_sessions WHERE token_hash = ?",
                    (token_hash,),
                )
                return None

            self._active_user_id = row["user_id"]
            return {
                "id": row["user_id"],
                "username": row["username"],
                "expires_at": expires_at,
            }

    def revoke_remembered_session(self, token):
        if not isinstance(token, str) or not token:
            return
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM remembered_sessions WHERE token_hash = ?",
                (self._remembered_token_hash(token),),
            )

    def logout(self):
        self._active_user_id = None

    def _require_active_user(self):
        if self._active_user_id is None:
            raise NotAuthenticatedError("Sign in before accessing payment records.")
        return self._active_user_id

    def _upsert_client(self, connection, record, user_id):
        account_number = record.get("account_number", "").strip()
        if account_number:
            client = connection.execute(
                "SELECT id, full_name, phone_number, sms_consent FROM clients "
                "WHERE owner_user_id = ? AND account_number = ?",
                (user_id, account_number),
            ).fetchone()
        else:
            client = connection.execute(
                "SELECT id, full_name, phone_number, sms_consent FROM clients "
                "WHERE owner_user_id = ? AND full_name = ? AND phone_number = ? "
                "AND account_number = ''",
                (
                    user_id,
                    record["client_name"].strip(),
                    record["phone_number"],
                ),
            ).fetchone()

        consent = record.get("sms_consent")
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        if client:
            if consent is not None and bool(consent) != bool(client["sms_consent"]):
                connection.execute(
                    "UPDATE clients SET full_name = ?, phone_number = ?, "
                    "sms_consent = ?, consent_updated_at = ? WHERE id = ?",
                    (
                        record["client_name"].strip(),
                        record["phone_number"],
                        int(consent),
                        now_iso,
                        client["id"],
                    ),
                )
            else:
                connection.execute(
                    "UPDATE clients SET full_name = ?, phone_number = ? "
                    "WHERE id = ?",
                    (
                        record["client_name"].strip(),
                        record["phone_number"],
                        client["id"],
                    ),
                )
            return client["id"]

        cursor = connection.execute(
            "INSERT INTO clients "
            "(full_name, phone_number, account_number, sms_consent, "
            "consent_updated_at, created_at, owner_user_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                record["client_name"].strip(),
                record["phone_number"],
                account_number,
                int(bool(consent)),
                now_iso if consent is not None else None,
                now_iso,
                user_id,
            ),
        )
        return cursor.lastrowid

    def _insert_payment(self, connection, record, user_id):
        client_id = self._upsert_client(connection, record, user_id)
        cursor = connection.execute(
            """
            INSERT INTO payments (
                client_id, amount_paid, currency, payment_date,
                transaction_reference, payment_method, additional_fields, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client_id,
                str(record["amount_paid"]),
                "USD",
                str(record["payment_date"]),
                record.get("transaction_reference", ""),
                record.get("payment_method", ""),
                json.dumps(record.get("additional_fields", {}), ensure_ascii=False),
                datetime.now().astimezone().isoformat(timespec="seconds"),
            ),
        )
        return cursor.lastrowid

    def record_payment(self, record):
        user_id = self._require_active_user()
        with self.connect() as connection:
            return self._insert_payment(connection, record, user_id)

    def import_payments(self, records):
        user_id = self._require_active_user()
        with self.connect() as connection:
            return [
                self._insert_payment(connection, row, user_id)
                for row in records
            ]

    @staticmethod
    def _hydrate_payment(row):
        payment = dict(row)
        payment["additional_fields"] = json.loads(payment["additional_fields"])
        payment["sms_consent"] = bool(payment["sms_consent"])
        return payment

    @staticmethod
    def _build_payment_filter(user_id, search="", status_filter="", payment_ids=None):
        clauses = ["c.owner_user_id = ?"]
        params = [user_id]
        search_clean = (search or "").strip()
        if search_clean:
            search_value = f"%{search_clean}%"
            clauses.append(
                "(c.full_name LIKE ? OR c.phone_number LIKE ? "
                "OR c.account_number LIKE ? OR p.transaction_reference LIKE ?)"
            )
            params.extend([search_value, search_value, search_value, search_value])

        status_clean = (status_filter or "").strip().casefold()
        if status_clean in {"pending", "sending", "sent", "failed"}:
            clauses.append("p.sms_status = ?")
            params.append(status_clean)
        elif status_clean == "unsent":
            clauses.append("p.sms_status IN ('pending', 'failed')")

        if payment_ids is not None:
            id_list = [int(pid) for pid in payment_ids]
            if not id_list:
                return None, []
            placeholders = ",".join("?" for _ in id_list)
            clauses.append(f"p.id IN ({placeholders})")
            params.extend(id_list)

        return " AND ".join(clauses), params

    def list_payments(self, search="", limit=20, offset=0, status_filter=""):
        user_id = self._require_active_user()
        where_sql, params = self._build_payment_filter(
            user_id, search=search, status_filter=status_filter
        )
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT p.*, c.full_name, c.phone_number, c.account_number,
                       c.sms_consent
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE {where_sql}
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        return [self._hydrate_payment(row) for row in rows]

    def count_payments(self, search="", status_filter=""):
        user_id = self._require_active_user()
        where_sql, params = self._build_payment_filter(
            user_id, search=search, status_filter=status_filter
        )
        with self.connect() as connection:
            return connection.execute(
                f"""
                SELECT COUNT(*)
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE {where_sql}
                """,
                params,
            ).fetchone()[0]

    def list_payment_ids(self, search="", status_filter=""):
        user_id = self._require_active_user()
        where_sql, params = self._build_payment_filter(
            user_id,
            search=search,
            status_filter=status_filter,
        )
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT p.id
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE {where_sql}
                ORDER BY p.created_at DESC, p.id DESC
                """,
                params,
            ).fetchall()
        return [row["id"] for row in rows]

    def delete_payments(self, payment_ids):
        user_id = self._require_active_user()
        ids = sorted({int(payment_id) for payment_id in payment_ids})
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as connection:
            sending = connection.execute(
                f"""
                SELECT COUNT(*)
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE c.owner_user_id = ? AND p.id IN ({placeholders})
                  AND p.sms_status = 'sending'
                """,
                (user_id, *ids),
            ).fetchone()[0]
            if sending:
                raise ValueError(
                    "Wait for selected SMS messages to finish before deleting records."
                )
            cursor = connection.execute(
                f"""
                DELETE FROM payments
                WHERE id IN ({placeholders})
                  AND EXISTS (
                      SELECT 1 FROM clients c
                      WHERE c.id = payments.client_id
                        AND c.owner_user_id = ?
                  )
                """,
                (*ids, user_id),
            )
            return cursor.rowcount

    def list_clients(self, search="", limit=100, offset=0):
        user_id = self._require_active_user()
        clauses = ["c.owner_user_id = ?"]
        params = [user_id]
        search_clean = (search or "").strip()
        if search_clean:
            search_value = f"%{search_clean}%"
            clauses.append(
                "(c.full_name LIKE ? OR c.phone_number LIKE ? "
                "OR c.account_number LIKE ?)"
            )
            params.extend((search_value, search_value, search_value))
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT c.id, c.full_name, c.phone_number, c.account_number,
                       c.sms_consent, c.consent_updated_at, c.created_at,
                       COUNT(p.id) AS payment_count
                FROM clients c
                LEFT JOIN payments p ON p.client_id = c.id
                WHERE {' AND '.join(clauses)}
                GROUP BY c.id
                ORDER BY c.full_name COLLATE NOCASE, c.id
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_clients(self, search=""):
        user_id = self._require_active_user()
        clauses = ["owner_user_id = ?"]
        params = [user_id]
        search_clean = (search or "").strip()
        if search_clean:
            search_value = f"%{search_clean}%"
            clauses.append(
                "(full_name LIKE ? OR phone_number LIKE ? OR account_number LIKE ?)"
            )
            params.extend((search_value, search_value, search_value))
        with self.connect() as connection:
            return connection.execute(
                f"SELECT COUNT(*) FROM clients WHERE {' AND '.join(clauses)}",
                params,
            ).fetchone()[0]

    def create_named_sms_batch(self, batch_name, message_template, records, messages):
        user_id = self._require_active_user()
        batch_name = batch_name.strip()
        if not batch_name or len(batch_name) > 200:
            raise ValueError("Batch name must be between 1 and 200 characters.")
        if len(message_template) > 2000:
            raise ValueError("The SMS template must be 2,000 characters or fewer.")
        if not records or len(records) != len(messages):
            raise ValueError("A batch needs matching payment records and messages.")
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as connection:
            batch_cursor = connection.execute(
                """
                INSERT INTO named_sms_batches
                    (owner_user_id, batch_name, message_template, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, batch_name, message_template, now_iso),
            )
            batch_id = batch_cursor.lastrowid
            for record, message in zip(records, messages):
                payment_id = self._insert_payment(connection, record, user_id)
                payment = connection.execute(
                    """
                    SELECT p.client_id, c.full_name, c.phone_number, c.account_number
                    FROM payments p
                    JOIN clients c ON c.id = p.client_id
                    WHERE p.id = ? AND c.owner_user_id = ?
                    """,
                    (payment_id, user_id),
                ).fetchone()
                if payment is None:
                    raise RuntimeError("The imported batch payment could not be found.")
                connection.execute(
                    """
                    INSERT INTO named_sms_batch_items (
                        batch_id, client_id, source_payment_id, full_name,
                        phone_number, account_number, amount_paid, currency,
                        payment_date, transaction_reference, payment_method,
                        additional_fields, sms_consent, message
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'USD', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        batch_id,
                        payment["client_id"],
                        payment_id,
                        payment["full_name"],
                        payment["phone_number"],
                        payment["account_number"],
                        str(record["amount_paid"]),
                        str(record["payment_date"]),
                        record.get("transaction_reference", ""),
                        record.get("payment_method", ""),
                        json.dumps(
                            record.get("additional_fields", {}),
                            ensure_ascii=False,
                        ),
                        int(bool(record.get("sms_consent"))),
                        message,
                    ),
                )
        return batch_id

    def list_named_sms_batches(self, limit=100):
        user_id = self._require_active_user()
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT b.id, b.batch_name, b.message_template, b.created_at,
                       COUNT(i.id) AS recipient_count,
                       SUM(CASE WHEN i.sms_status = 'sent' THEN 1 ELSE 0 END)
                           AS sent_count,
                       SUM(CASE WHEN i.sms_status = 'failed' THEN 1 ELSE 0 END)
                           AS failed_count
                FROM named_sms_batches b
                LEFT JOIN named_sms_batch_items i ON i.batch_id = b.id
                WHERE b.owner_user_id = ?
                GROUP BY b.id
                ORDER BY b.created_at DESC, b.id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_named_sms_batch(self, batch_id):
        user_id = self._require_active_user()
        with self.connect() as connection:
            batch = connection.execute(
                """
                SELECT id, batch_name, message_template, created_at
                FROM named_sms_batches
                WHERE id = ? AND owner_user_id = ?
                """,
                (batch_id, user_id),
            ).fetchone()
            if batch is None:
                return None
            items = connection.execute(
                """
                SELECT i.*, c.sms_consent AS current_sms_consent
                FROM named_sms_batch_items i
                JOIN named_sms_batches b ON b.id = i.batch_id
                JOIN clients c ON c.id = i.client_id
                WHERE i.batch_id = ? AND b.owner_user_id = ?
                ORDER BY i.id
                """,
                (batch_id, user_id),
            ).fetchall()
        result = dict(batch)
        result["items"] = []
        for row in items:
            item = dict(row)
            item["additional_fields"] = json.loads(item["additional_fields"])
            item["sms_consent"] = bool(item["sms_consent"])
            item["current_sms_consent"] = bool(item["current_sms_consent"])
            result["items"].append(item)
        return result

    def update_named_sms_batch_item(
        self,
        batch_id,
        item_id,
        *,
        status,
        provider_message_id="",
        error="",
    ):
        user_id = self._require_active_user()
        if status not in {"pending", "sending", "sent", "failed"}:
            raise ValueError("Invalid named batch message status.")
        sent_at = (
            datetime.now().astimezone().isoformat(timespec="seconds")
            if status == "sent"
            else None
        )
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE named_sms_batch_items
                SET sms_status = ?,
                    provider_message_id = COALESCE(NULLIF(?, ''), provider_message_id),
                    last_error = ?,
                    sms_sent_at = COALESCE(?, sms_sent_at)
                WHERE id = ? AND batch_id = ?
                  AND EXISTS (
                      SELECT 1 FROM named_sms_batches b
                      WHERE b.id = named_sms_batch_items.batch_id
                        AND b.owner_user_id = ?
                  )
                """,
                (
                    status,
                    provider_message_id[:255],
                    str(error)[:500],
                    sent_at,
                    item_id,
                    batch_id,
                    user_id,
                ),
            )
            return cursor.rowcount == 1

    def claim_named_sms_batch_item(self, batch_id, item_id):
        user_id = self._require_active_user()
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE named_sms_batch_items
                SET sms_status = 'sending', last_error = ''
                WHERE id = ? AND batch_id = ? AND sms_status <> 'sending'
                  AND EXISTS (
                      SELECT 1
                      FROM named_sms_batches b
                      JOIN clients c ON c.id = named_sms_batch_items.client_id
                      WHERE b.id = named_sms_batch_items.batch_id
                        AND b.owner_user_id = ?
                        AND c.owner_user_id = ?
                        AND c.sms_consent = 1
                  )
                """,
                (item_id, batch_id, user_id, user_id),
            )
            return cursor.rowcount == 1

    def delete_named_sms_batch(self, batch_id):
        user_id = self._require_active_user()
        with self.connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM named_sms_batches
                WHERE id = ? AND owner_user_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM named_sms_batch_items
                      WHERE batch_id = named_sms_batches.id
                        AND sms_status = 'sending'
                  )
                """,
                (batch_id, user_id),
            )
            return cursor.rowcount == 1

    def list_batch_payments(self, *, search="", status_filter="", payment_ids=None):
        user_id = self._require_active_user()
        where_sql, params = self._build_payment_filter(
            user_id,
            search=search,
            status_filter=status_filter,
            payment_ids=payment_ids,
        )
        if where_sql is None:
            return []
        with self.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT p.*, c.full_name, c.phone_number, c.account_number,
                       c.sms_consent
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE {where_sql}
                ORDER BY p.created_at DESC, p.id DESC
                """,
                params,
            ).fetchall()
        return [self._hydrate_payment(row) for row in rows]

    def counts(self):
        user_id = self._require_active_user()
        with self.connect() as connection:
            return {
                "clients": connection.execute(
                    "SELECT COUNT(*) FROM clients WHERE owner_user_id = ?",
                    (user_id,),
                ).fetchone()[0],
                "payments": connection.execute(
                    """
                    SELECT COUNT(*) FROM payments p
                    JOIN clients c ON c.id = p.client_id
                    WHERE c.owner_user_id = ?
                    """,
                    (user_id,),
                ).fetchone()[0],
                "pending": connection.execute(
                    """
                    SELECT COUNT(*) FROM payments p
                    JOIN clients c ON c.id = p.client_id
                    WHERE c.owner_user_id = ? AND p.sms_status = 'pending'
                    """,
                    (user_id,),
                ).fetchone()[0],
            }

    @staticmethod
    def _sql_literal(value):
        if value is None:
            return "NULL"
        if isinstance(value, bytes):
            return "X'" + value.hex() + "'"
        if isinstance(value, (int, float)):
            return str(value)
        return "'" + str(value).replace("'", "''") + "'"

    def export_account_csv(self, path):
        user_id = self._require_active_user()
        headers = (
            "payment_id",
            "client_id",
            "client_name",
            "phone_number",
            "account_number",
            "sms_consent",
            "amount_paid",
            "currency",
            "payment_date",
            "transaction_reference",
            "payment_method",
            "sms_status",
            "sms_message",
            "provider_message_id",
            "last_sms_error",
            "sms_sent_at",
            "payment_created_at",
            "additional_fields",
        )
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT p.id AS payment_id, c.id AS client_id,
                       c.full_name AS client_name, c.phone_number,
                       c.account_number, c.sms_consent, p.amount_paid, p.currency,
                       p.payment_date, p.transaction_reference, p.payment_method,
                       p.sms_status, p.sms_message, p.provider_message_id,
                       p.last_sms_error, p.sms_sent_at, p.created_at AS payment_created_at,
                       p.additional_fields
                FROM clients c
                LEFT JOIN payments p ON p.client_id = c.id
                WHERE c.owner_user_id = ?
                ORDER BY p.created_at DESC, p.id DESC, c.id
                """,
                (user_id,),
            ).fetchall()

        export_path = Path(path)
        with export_path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=headers)
            writer.writeheader()
            writer.writerows(dict(row) for row in rows)
        return export_path

    def export_account_sql(self, path):
        user_id = self._require_active_user()
        client_columns = (
            "id",
            "full_name",
            "phone_number",
            "account_number",
            "sms_consent",
            "consent_updated_at",
            "created_at",
        )
        payment_columns = (
            "id",
            "client_id",
            "amount_paid",
            "currency",
            "payment_date",
            "transaction_reference",
            "payment_method",
            "additional_fields",
            "sms_status",
            "sms_message",
            "provider_message_id",
            "last_sms_error",
            "sms_sent_at",
            "created_at",
        )
        campaign_columns = (
            "id",
            "campaign_name",
            "mode",
            "message_template",
            "eligible_count",
            "sent_count",
            "failed_count",
            "skipped_count",
            "notes",
            "created_at",
        )
        named_batch_columns = (
            "id",
            "batch_name",
            "message_template",
            "created_at",
        )
        named_batch_item_columns = (
            "id",
            "batch_id",
            "client_id",
            "source_payment_id",
            "full_name",
            "phone_number",
            "account_number",
            "amount_paid",
            "currency",
            "payment_date",
            "transaction_reference",
            "payment_method",
            "additional_fields",
            "sms_consent",
            "message",
            "sms_status",
            "provider_message_id",
            "last_error",
            "sms_sent_at",
        )
        with self.connect() as connection:
            clients = connection.execute(
                f"SELECT {', '.join(client_columns)} FROM clients "
                "WHERE owner_user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            payments = connection.execute(
                f"""
                SELECT {', '.join(f'p.{column}' for column in payment_columns)}
                FROM payments p
                JOIN clients c ON c.id = p.client_id
                WHERE c.owner_user_id = ?
                ORDER BY p.id
                """,
                (user_id,),
            ).fetchall()
            campaigns = connection.execute(
                f"SELECT {', '.join(campaign_columns)} FROM batch_campaigns "
                "WHERE owner_user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            named_batches = connection.execute(
                f"SELECT {', '.join(named_batch_columns)} FROM named_sms_batches "
                "WHERE owner_user_id = ? ORDER BY id",
                (user_id,),
            ).fetchall()
            named_batch_items = connection.execute(
                f"""
                SELECT {', '.join(f'i.{column}' for column in named_batch_item_columns)}
                FROM named_sms_batch_items i
                JOIN named_sms_batches b ON b.id = i.batch_id
                WHERE b.owner_user_id = ?
                ORDER BY i.id
                """,
                (user_id,),
            ).fetchall()

        script = [
            "-- Flexi Pay account data export. Authentication secrets are excluded.",
            "PRAGMA foreign_keys = ON;",
            "BEGIN TRANSACTION;",
            """
            CREATE TABLE clients (
                id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                phone_number TEXT NOT NULL,
                account_number TEXT NOT NULL DEFAULT '',
                sms_consent INTEGER NOT NULL DEFAULT 0,
                consent_updated_at TEXT,
                created_at TEXT NOT NULL
            );
            """.strip(),
            """
            CREATE TABLE payments (
                id INTEGER PRIMARY KEY,
                client_id INTEGER NOT NULL REFERENCES clients(id),
                amount_paid TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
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
            """.strip(),
            """
            CREATE TABLE batch_campaigns (
                id INTEGER PRIMARY KEY,
                campaign_name TEXT NOT NULL,
                mode TEXT NOT NULL,
                message_template TEXT NOT NULL DEFAULT '',
                eligible_count INTEGER NOT NULL DEFAULT 0,
                sent_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                skipped_count INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """.strip(),
            """
            CREATE TABLE named_sms_batches (
                id INTEGER PRIMARY KEY,
                batch_name TEXT NOT NULL,
                message_template TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """.strip(),
            """
            CREATE TABLE named_sms_batch_items (
                id INTEGER PRIMARY KEY,
                batch_id INTEGER NOT NULL REFERENCES named_sms_batches(id)
                    ON DELETE CASCADE,
                client_id INTEGER NOT NULL REFERENCES clients(id),
                source_payment_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                phone_number TEXT NOT NULL,
                account_number TEXT NOT NULL DEFAULT '',
                amount_paid TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                payment_date TEXT NOT NULL,
                transaction_reference TEXT NOT NULL DEFAULT '',
                payment_method TEXT NOT NULL DEFAULT '',
                additional_fields TEXT NOT NULL DEFAULT '{}',
                sms_consent INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL,
                sms_status TEXT NOT NULL DEFAULT 'pending',
                provider_message_id TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                sms_sent_at TEXT
            );
            """.strip(),
        ]
        for table, columns, rows in (
            ("clients", client_columns, clients),
            ("payments", payment_columns, payments),
            ("batch_campaigns", campaign_columns, campaigns),
            ("named_sms_batches", named_batch_columns, named_batches),
            ("named_sms_batch_items", named_batch_item_columns, named_batch_items),
        ):
            for row in rows:
                values = ", ".join(
                    self._sql_literal(row[column]) for column in columns
                )
                script.append(
                    f"INSERT INTO {table} ({', '.join(columns)}) "
                    f"VALUES ({values});"
                )
        script.append("COMMIT;")

        export_path = Path(path)
        export_path.write_text("\n\n".join(script) + "\n", encoding="utf-8")
        return export_path

    def get_payment(self, payment_id):
        user_id = self._require_active_user()
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT p.*, c.full_name, c.phone_number, c.account_number,
                       c.sms_consent
                FROM payments p JOIN clients c ON c.id = p.client_id
                WHERE p.id = ? AND c.owner_user_id = ?
                """,
                (payment_id, user_id),
            ).fetchone()
        if row is None:
            return None
        payment = dict(row)
        payment["additional_fields"] = json.loads(payment["additional_fields"])
        payment["sms_consent"] = bool(payment["sms_consent"])
        return payment

    def claim_sms(self, payment_id, resend=False):
        user_id = self._require_active_user()
        eligible = ("sent",) if resend else ("pending", "failed")
        placeholders = ",".join("?" for _ in eligible)
        with self.connect() as connection:
            cursor = connection.execute(
                f"""
                UPDATE payments
                SET sms_status = 'sending', last_sms_error = ''
                WHERE id = ?
                  AND sms_status IN ({placeholders})
                  AND EXISTS (
                      SELECT 1 FROM clients
                      WHERE clients.id = payments.client_id
                        AND clients.sms_consent = 1
                        AND clients.owner_user_id = ?
                  )
                """,
                (payment_id, *eligible, user_id),
            )
            return cursor.rowcount == 1

    def complete_sms(self, payment_id, message, provider_message_id):
        user_id = self._require_active_user()
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE payments SET sms_status = 'sent', sms_message = ?,
                    provider_message_id = ?, sms_sent_at = ?, last_sms_error = ''
                WHERE id = ? AND sms_status = 'sending'
                  AND EXISTS (
                      SELECT 1 FROM clients
                      WHERE clients.id = payments.client_id
                        AND clients.owner_user_id = ?
                  )
                """,
                (
                    message,
                    provider_message_id,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                    payment_id,
                    user_id,
                ),
            )

    def fail_sms(self, payment_id, error, resend=False):
        user_id = self._require_active_user()
        status = "sent" if resend else "failed"
        with self.connect() as connection:
            connection.execute(
                """
                UPDATE payments SET sms_status = ?, last_sms_error = ?
                WHERE id = ? AND sms_status = 'sending'
                  AND EXISTS (
                      SELECT 1 FROM clients
                      WHERE clients.id = payments.client_id
                        AND clients.owner_user_id = ?
                  )
                """,
                (status, str(error)[:500], payment_id, user_id),
            )

    def save_consent(self, client_id, consent):
        user_id = self._require_active_user()
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as connection:
            connection.execute(
                "UPDATE clients SET sms_consent = ?, consent_updated_at = ? "
                "WHERE id = ? AND owner_user_id = ?",
                (int(consent), now_iso, client_id, user_id),
            )

    def bulk_save_consent(self, client_ids, consent):
        user_id = self._require_active_user()
        ids = sorted({int(cid) for cid in client_ids})
        if not ids:
            return 0
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        placeholders = ",".join("?" for _ in ids)
        with self.connect() as connection:
            cursor = connection.execute(
                f"UPDATE clients SET sms_consent = ?, consent_updated_at = ? "
                f"WHERE owner_user_id = ? AND id IN ({placeholders})",
                (int(consent), now_iso, user_id, *ids),
            )
            return cursor.rowcount

    def record_batch_campaign(
        self,
        *,
        campaign_name,
        mode,
        message_template="",
        eligible_count=0,
        sent_count=0,
        failed_count=0,
        skipped_count=0,
        notes="",
    ):
        user_id = self._require_active_user()
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO batch_campaigns (
                    owner_user_id, campaign_name, mode, message_template,
                    eligible_count, sent_count, failed_count, skipped_count,
                    notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    campaign_name[:255],
                    mode,
                    message_template[:2000],
                    int(eligible_count),
                    int(sent_count),
                    int(failed_count),
                    int(skipped_count),
                    notes[:2000],
                    now_iso,
                ),
            )
            return cursor.lastrowid

    def list_batch_campaigns(self, limit=25):
        user_id = self._require_active_user()
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM batch_campaigns
                WHERE owner_user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]
