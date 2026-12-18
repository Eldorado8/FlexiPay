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

Enter SMSPoP credentials in the dashboard's **SMS settings**. The API key is
encrypted with Windows DPAPI and saved for the current Windows user, separate
from the payment database. The project-root `.env` file and process environment
remain supported as fallbacks. Keep the token out of source code and do not
package a real token with the app.

## Features

- Add payment records and record or revoke SMS consent.
- Create and sign in to local accounts; payment records are isolated by account.
- Import UTF-8 CSV files after validating all rows, using the Windows file
  picker or by dragging a `.csv` onto the app window.
- Search and page through local payment records.
- Select all payment records matching the current search and status filter,
  then delete selected payment records after confirmation. Contact details and
  saved batch snapshots are kept.
- Search all account contacts from the **Clients** navigation item, including
  contacts imported from named-batch CSV files.
- Create named SMS batches from payment CSV files. Each batch saves its
  recipients and rendered messages for later inspection or exact-message resend;
  batch deletion does not delete the imported payments or contacts. Current SMS
  consent is checked again before each saved-batch message is sent.
- Show a startup screen while the local database, saved sign-in, and SMSPoP
  settings are checked in the background.
- Keep the dashboard open in the Windows system tray when closing its window;
  use the tray menu to reopen the app or exit it.
- Optionally remember a local sign-in for 24 hours; signing out revokes it.
- The packaged Windows app checks GitHub Releases on startup and daily, downloads
  newer installers automatically, and verifies the GitHub SHA-256 digest before
  asking you to install and restart. Choose **Check updates** in the dashboard
  header to check on demand.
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

## Windows releases and automatic updates

Automatic updates are available in the packaged Windows app, not when running
from Python source. The updater uses public GitHub Releases for
`Eldorado8/FlexiPay`; the repository must be public so the app can check and
download releases without embedding a GitHub credential.

### Build the installer locally

Run these commands from the project root. They create a multi-size Windows icon,
bundle the Python/Kivy dependencies, then compile the installer:

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\flexipay_kivy\requirements-build.txt
.\.venv\Scripts\python.exe -c "from pathlib import Path; from PIL import Image; Path('build').mkdir(parents=True, exist_ok=True); Image.open(Path('flexipay_kivy') / 'assets' / 'flexipay_window_icon.png').save(Path('build') / 'flexipay.ico', format='ICO', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --windowed --onedir --name FlexiPay --icon .\build\flexipay.ico --add-data ".\flexipay_kivy\main.kv;flexipay_kivy" --add-data ".\flexipay_kivy\assets;flexipay_kivy\assets" --collect-data kivymd --collect-submodules kivymd --collect-all pystray --collect-all PIL .\run_flexipay.py
$version = & .\.venv\Scripts\python.exe -c "from flexipay_kivy.version import __version__; print(__version__)"
& "C:\Program Files\Inno Setup 7\ISCC.exe" "/DAppVersion=$version" ".\flexipay_kivy\installer.iss"
```

Use a stable Inno Setup release for installers you plan to distribute. If the
compiler identifies itself as a preview, use it for local testing only.

The installer is written to `dist\installer\FlexiPay-Setup.exe`. It contains
the app and its bundled dependencies; users do not need to install Python or
the project's packages separately.

The GitHub Actions workflow builds the app and publishes `FlexiPay-Setup.exe`
whenever a `v*.*.*` tag is pushed. For the first release, publish the current
`1.0.0` version. For later releases, update `__version__` in `version.py` to
match the new tag, push the commit, then push a matching tag. For example:

```powershell
git tag -a v1.0.1 -m "Flexi Pay v1.0.1"
git push origin v1.0.1
```

Wait for the **Build and publish Windows release** workflow to finish. It runs
the standalone tests, packages the Windows app, creates a per-user installer,
and attaches the installer to the GitHub Release. Users install that release
once; later releases are detected by the app. Do not publish a release tag
until its matching `version.py` change has been pushed.

## Tests

Run the standalone data and API-client tests from the project root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s flexipay_kivy -p "test_*.py" -v
```

The SMSPoP API tests are mocked and do not send real SMS messages.
