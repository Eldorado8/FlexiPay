# Flexi Pay payment SMS

The Django app at `/` records client payments, imports payment CSV files, and
can send an individual payment receipt through SMSPoP. It does not
send messages automatically when a payment is entered or imported.

## Start the app

From the project directory in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8080
```

Open <http://127.0.0.1:8080/> and sign in with the superuser account. On Windows,
ports `7917` through `8016` may be reserved, so use `8080` instead of Django's
default port `8000`. All client,
payment, import, and send pages require sign-in.

## UI components

The login and dashboard use the shadcn MCP registry's Card, Button, Input,
Badge, Alert, and Table patterns. They are adapted as native HTML and CSS in
Django templates so the app stays vanilla Django and does not add a React or
Node frontend dependency.

## CSV format

Use **Download the CSV header template** on the dashboard for the supported
columns. At minimum, include a client name, phone number, and amount paid.
Recognized column variants include `name` / `client_name`,
`phone` / `phone_number` / `contact_number`, and
`amount` / `amount_paid` / `deposit`.

Optional columns include `account_number`, `currency`, `payment_date`,
`transaction_reference`, `payment_method`, and `sms_consent`. Other columns
are preserved with each payment in its extra details. Phone numbers should
include their country code (for example `+256...`) so the provider can route
them correctly. Payment dates may be ISO (`YYYY-MM-DD`) or slash-separated.

The importer validates the full file before saving any records, accepts UTF-8
CSV files up to 5 MB and 5,000 rows, and reports invalid rows. It reuses a
client with the same account number; without one, it matches the same name and
phone number.

## Configure SMSPoP

The app loads `.env` from the project directory when Django starts. Add the
SMSPoP API token and an approved sender ID to that file:

```dotenv
SMSPOP_API_KEY=your-sms-pop-api-token
SMSPOP_SENDER_ID=your-approved-sender-id
```

Create the token and sender ID in the SMSPoP dashboard. Sender IDs must be
approved for the network(s) you intend to use. Keep the token in `.env`; it is
not stored in the database, and `.env` is excluded by `.gitignore`. Environment
variables already set in PowerShell take precedence over values in `.env`.

SMSPoP currently supports Zimbabwe Econet and NetOne mobile numbers only. The
app accepts Zimbabwe mobile formats such as `0771234567` and `+263771234567`;
non-Zimbabwe numbers are rejected before contacting the provider. A number's
network also needs to support the selected approved sender ID.

After setting both values, restart the Django server. The dashboard will show
that SMS is configured. Select **Send SMS** on a payment to send its receipt.
The client must have SMS consent recorded; imports only grant consent when the
CSV has a positive `sms_consent` value. Sent receipts show a **Resend SMS**
button; confirm the prompt to send another copy. A failed resend leaves the
original receipt marked as sent. Failed initial sends can also be retried
explicitly. SMSPoP's `sent` status means accepted by the network, not confirmed
delivered; configure a delivery report webhook in SMSPoP if you need handset
delivery status.

To send a one-off real test SMS with a custom message, start a terminal in
`flexi_sms_app` and run:

```powershell
python send_test_sms.py
```

Enter the Zimbabwe recipient number and message when prompted. The script
requires you to confirm the recipient opted in, then type `SEND` to authorize
the real message; SMSPoP may charge account credits. The script uses the API
key and approved sender ID from the project `.env`.

The default receipt text can be overridden with `FLEXIPAY_SMS_TEMPLATE`. It
supports `$name`, `$amount`, `$payment_date`, `$account_number`,
`$transaction_reference`, `$payment_method`, and `$phone_number`, plus extra
CSV columns converted to lowercase underscore placeholders (for example,
`loan_balance` becomes `$loan_balance`).

## Provider reference

Flexi Pay sends a JSON `POST` to SMSPoP's `/api/campaigns` endpoint,
authenticating with the API token as a Bearer token. See the
[SMSPoP API documentation](https://smspop.co.zw/documentation).
