# Flexi Pay Kivy desktop app

This is a standalone Windows desktop app. It does not connect to Django or use
the Django database. Payment and client records are stored in a separate
SQLite database under `%LOCALAPPDATA%\FlexiPayKivy`.
The interface is defined in `main.kv` using KivyMD Material Design widgets;
Python modules contain application, storage, CSV, and SMSPoP logic.
The desktop window opens maximized and can be restored or resized normally.
The supplied FlexiPay logo is bundled at `flexipay_kivy\assets\flexipay_logo.png`
and displayed on the sign-in and dashboard screens. Its mark is also used as
the application window icon.
The dashboard header has a centered icon navigation bar; the account item shows
the signed-in username, and the FlexiPay logo remains at the left.

## Local accounts

Create a username and password on first launch, then sign in on later launches.
Passwords are stored as salted PBKDF2 hashes, not plaintext. Each account sees
only its own payment records. Existing records from earlier versions are
assigned to the first account created after this update.

## Run it

From the project root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r flexipay_kivy\requirements.txt
.\.venv\Scripts\python.exe -m flexipay_kivy.main
```

The requirements install Kivy 2.3.2, KivyMD 2.0.0, Pillow, and pystray.

The app loads `SMSPOP_API_KEY` and `SMSPOP_SENDER_ID` from the project-root
`.env` file or the process environment. Keep the token out of source code and
do not package a real token with the app.

## Features

- Add payment records and record or revoke SMS consent.
- Create and sign in to local accounts; payment records are isolated by account.
- Import UTF-8 CSV files after validating all rows, using the Windows file
  picker or by dragging a `.csv` onto the app window.
- Search and page through local payment records.
- Keep the dashboard open in the Windows system tray when closing its window;
  use the tray menu to reopen the app or exit it.
- Optionally remember a local sign-in for 24 hours; signing out revokes it.
- Export the signed-in account's client and payment data to CSV or SQL from
  the account menu. Exports do not include passwords or other accounts.
- Send a payment receipt through SMSPoP, with explicit confirmation before
  sending or resending. A resend failure preserves the previous sent status.
- Customize the receipt template; the setting is saved locally, not in Django.

New manual and CSV-imported payments are always recorded in USD. The amount
entry shows a fixed USD prefix inside the field, and any `currency` column in
an older CSV is ignored. Existing historical payments keep their saved
currency.

SMSPoP only accepts supported Zimbabwe Econet and NetOne numbers with a sender
ID approved for the recipient's network. Provider `sent` means accepted by the
network, not confirmed handset delivery. Real messages can use SMSPoP credits.
The token remains on this PC; this app is intended for local use, not
distribution with your token.

## Tests

Run the standalone data and API-client tests from the project root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s flexipay_kivy -p "test_*.py" -v
```

The SMSPoP API tests are mocked and do not send real SMS messages.
