import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import threading

from kivy.clock import Clock
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.metrics import dp
from kivy.properties import (
    BooleanProperty,
    DictProperty,
    ListProperty,
    NumericProperty,
    ObjectProperty,
    StringProperty,
)
from kivy.uix.screenmanager import ScreenManager
from kivy.uix.widget import Widget
from kivymd.app import MDApp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDButton, MDButtonText, MDIconButton
from kivymd.uix.card import MDCard
from kivymd.uix.dialog import (
    MDDialog,
    MDDialogButtonContainer,
    MDDialogContentContainer,
    MDDialogHeadlineText,
    MDDialogSupportingText,
)
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDIcon, MDLabel
from kivymd.uix.relativelayout import MDRelativeLayout
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.selectioncontrol import MDCheckbox
from kivymd.uix.screen import MDScreen
from kivymd.uix.textfield import (
    MDTextField,
    MDTextFieldHintText,
    MDTextFieldLeadingIcon,
)

from .csv_import import CsvImportError, parse_csv, write_csv_template
from .sms_pop import (
    BatchItem,
    BatchPlan,
    DEFAULT_TEMPLATE,
    SmsPopAuthError,
    SmsPopError,
    clear_saved_sms_pop_credentials,
    format_phone_number_for_display,
    load_sms_pop_config,
    normalize_zimbabwe_number,
    prepare_batch_plan,
    render_receipt,
    save_sms_pop_credentials,
    send_message,
)
from .storage import AuthenticationError, FlexiStore, app_data_directory
from .updater import UpdateError, download_installer, find_latest_update
from .version import __version__


APP_PACKAGE_DIRECTORY = Path(
    getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)
) / "flexipay_kivy"


COLORS = {
    "canvas": (0.969, 0.973, 0.992, 1),
    "paper": (1, 1, 1, 1),
    "ink": (0, 0, 0.400, 1),
    "muted": (0.286, 0.286, 0.455, 1),
    "navy": (0, 0, 0.400, 1),
    "orange": (1, 0.400, 0, 1),
    "red": (0.729, 0.102, 0.102, 1),
}


class FlexiPayRoot(MDScreen):
    current_username = StringProperty("")
    active_nav = StringProperty("home")
    nav_selection = DictProperty(
        {
            "home": True,
            "payments": False,
            "sms": False,
            "clients": False,
            "account": False,
        }
    )
    clients_count = StringProperty("0")
    payments_count = StringProperty("0")
    pending_count = StringProperty("0")
    page_note = StringProperty("")
    result_note = StringProperty("")
    form_error = StringProperty("")
    form_error_color = ListProperty(COLORS["red"])
    status_filter = StringProperty("")
    selected_count = NumericProperty(0)

    def set_active_nav(self, section):
        self.active_nav = section
        self.nav_selection = {
            name: name == section
            for name in ("home", "payments", "sms", "clients", "account")
        }


class AuthScreen(MDScreen):
    auth_mode = StringProperty("login")
    message = StringProperty("")
    message_color = ListProperty(COLORS["red"])
    has_users = BooleanProperty(False)


class FlexiPayScreenManager(ScreenManager):
    pass


class StartupScreen(MDScreen):
    message = StringProperty("Preparing Flexi Pay...")
    error = StringProperty("")
    progress = NumericProperty(8)


class CenteredIcon(MDRelativeLayout):
    icon = StringProperty("")
    icon_color = ListProperty(COLORS["muted"])
    icon_size = NumericProperty(dp(20))


class PaymentRow(MDCard):
    payment = DictProperty({})
    selected = BooleanProperty(False)
    app_ref = ObjectProperty(None)


class ContactRow(MDCard):
    contact = DictProperty({})
    app_ref = ObjectProperty(None)


class FlexiPayApp(MDApp):
    title = "Flexi Pay - SMS Desk"
    today = StringProperty(date.today().isoformat())
    logo_path = StringProperty("")
    field_ids = {
        "client_name": "client_name",
        "phone_number": "phone_number",
        "account_number": "account_number",
        "amount_paid": "amount_paid",
        "payment_date": "payment_date",
        "transaction_reference": "transaction_reference",
        "payment_method": "payment_method",
    }

    def build(self):
        self.theme_cls.theme_style = "Light"
        self.theme_cls.primary_palette = "Orange"
        Window.size = (1380, 900)
        Window.maximize()
        Window.clearcolor = COLORS["canvas"]
        self._tray_icon = None
        self._tray_error = ""
        self._exit_requested = False
        self._remembered_token = None
        self._remember_expiration_event = None
        self._update_check_in_progress = False
        self._update_status = (
            f"Flexi Pay v{__version__}; automatic update check is unavailable "
            "when running from source."
        )
        Window.bind(on_request_close=self._on_window_close)
        self.logo_path = str(APP_PACKAGE_DIRECTORY / "assets" / "flexipay_logo.png")
        self.icon = str(APP_PACKAGE_DIRECTORY / "assets" / "flexipay_window_icon.png")
        Builder.load_file(str(APP_PACKAGE_DIRECTORY / "main.kv"))

        self.store = None
        self.config = None
        self.config_error = ""
        self.template = DEFAULT_TEMPLATE
        self.page = 0
        self.page_size = 50
        self.search_text = ""
        self.status_filter = ""
        self.contacts_page = 0
        self.contacts_page_size = 100
        self.selected_payment_ids = set()
        self.current_page_ids = []
        self._search_trigger = Clock.create_trigger(self._refresh_search, 0.3)
        self._sending_ids = set()
        self._batch_running = False
        self._batch_progress_dialog = None
        self._file_drop_bound = False
        self.root_manager = FlexiPayScreenManager()
        self.auth_widget = self.root_manager.get_screen("auth")
        self.root_widget = self.root_manager.get_screen("dashboard")
        self.loading_widget = self.root_manager.get_screen("loading")
        self._startup_in_progress = False
        self.root_manager.current = "loading"
        self._startup_progress = 8
        self._startup_progress_event = Clock.schedule_interval(
            self._advance_startup_progress,
            0.06,
        )
        Clock.schedule_once(self._start_background_initialization, 0)
        if getattr(sys, "frozen", False):
            Clock.schedule_once(self._schedule_startup_update_check, 0)
        return self.root_manager

    def _advance_startup_progress(self, _dt):
        self._startup_progress = (
            8 if self._startup_progress >= 94 else self._startup_progress + 1
        )
        self.loading_widget.progress = self._startup_progress

    def _schedule_startup_update_check(self, *_):
        Clock.schedule_once(self._check_for_updates, 8)

    def _start_background_initialization(self, *_):
        if self._startup_in_progress:
            return
        self._startup_in_progress = True
        self.loading_widget.message = "Checking local data and account settings..."
        self.loading_widget.error = ""

        def initialize():
            try:
                store = FlexiStore()
                has_users = store.has_users()
                template = self._load_template()
                try:
                    config = load_sms_pop_config(
                        credentials_path=self.sms_pop_credentials_path
                    )
                    config_error = ""
                except SmsPopError as error:
                    config = None
                    config_error = str(error)

                remembered_token = None
                remembered_user = None
                remembered_error = ""
                try:
                    remembered_token = (
                        self.remembered_session_path.read_text(
                            encoding="utf-8"
                        ).strip()
                    )
                except FileNotFoundError:
                    pass
                except (OSError, UnicodeDecodeError) as error:
                    remembered_error = (
                        f"Remembered sign-in could not be read: {error}"
                    )
                if remembered_token:
                    try:
                        remembered_user = store.authenticate_remembered_session(
                            remembered_token
                        )
                    except sqlite3.Error as error:
                        remembered_error = (
                            f"Remembered sign-in could not be checked: {error}"
                        )
                        remembered_user = None
                    if remembered_user is None and not remembered_error:
                        try:
                            self.remembered_session_path.unlink()
                        except FileNotFoundError:
                            pass
                        except OSError as error:
                            remembered_error = (
                                "Remembered sign-in expired, but its local token "
                                f"could not be removed: {error}"
                            )
                        else:
                            remembered_token = None
                            remembered_error = (
                                "Remembered sign-in expired. Please sign in again."
                            )
                Clock.schedule_once(
                    lambda *_: self._finish_startup(
                        store,
                        has_users,
                        template,
                        config,
                        config_error,
                        remembered_token,
                        remembered_user,
                        remembered_error,
                    ),
                    0,
                )
            except Exception as error:
                Clock.schedule_once(
                    lambda *_, detail=str(error): self._startup_failed(detail),
                    0,
                )

        threading.Thread(
            target=initialize,
            name="FlexiPayStartup",
            daemon=True,
        ).start()

    def _finish_startup(
        self,
        store,
        has_users,
        template,
        config,
        config_error,
        remembered_token,
        remembered_user,
        remembered_error,
    ):
        self._startup_in_progress = False
        if self._startup_progress_event is not None:
            self._startup_progress_event.cancel()
            self._startup_progress_event = None
        self.store = store
        self.template = template
        self.config = config
        self.config_error = config_error
        self.auth_widget.auth_mode = "signup" if not has_users else "login"
        self.auth_widget.has_users = has_users
        if remembered_error:
            self.auth_widget.message = remembered_error
            self.auth_widget.message_color = COLORS["orange"]
        if remembered_user:
            self._remembered_token = remembered_token
            self._activate_user(
                remembered_user,
                expires_at=remembered_user["expires_at"],
            )
        else:
            self.root_manager.current = "auth"

    def _startup_failed(self, error):
        self._startup_in_progress = False
        if self._startup_progress_event is not None:
            self._startup_progress_event.cancel()
            self._startup_progress_event = None
        self.loading_widget.message = "Flexi Pay could not finish starting."
        self.loading_widget.error = str(error)

    def retry_startup(self):
        self._start_background_initialization()

    @property
    def remembered_session_path(self):
        return app_data_directory() / "remembered_session.token"

    @property
    def sms_pop_credentials_path(self):
        return app_data_directory() / "sms_pop_credentials.dpapi"

    def _remove_remembered_session(self):
        path = self.remembered_session_path
        try:
            token = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            self._remembered_token = None
            return
        if token:
            self.store.revoke_remembered_session(token)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        self._remembered_token = None

    def _save_remembered_session(self):
        self._remove_remembered_session()
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
        self.store.remember_current_user(token, expires_at)
        try:
            self.remembered_session_path.write_text(token, encoding="utf-8")
        except OSError:
            self.store.revoke_remembered_session(token)
            raise
        self._remembered_token = token
        return expires_at

    def _restore_remembered_session(self):
        try:
            token = self.remembered_session_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as error:
            self.auth_widget.message = f"Remembered sign-in could not be read: {error}"
            return
        if not token:
            return
        try:
            user = self.store.authenticate_remembered_session(token)
        except sqlite3.Error as error:
            self.auth_widget.message = f"Remembered sign-in could not be checked: {error}"
            return
        if user is None:
            try:
                self.remembered_session_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                self.auth_widget.message = (
                    f"Remembered sign-in expired, but its local token could not be "
                    f"removed: {error}"
                )
                return
            self.auth_widget.message = "Remembered sign-in expired. Please sign in again."
            self.auth_widget.message_color = COLORS["orange"]
            return
        self._remembered_token = token
        self._activate_user(user, expires_at=user["expires_at"])

    def _activate_user(self, user, *, expires_at=None):
        self.root_widget.current_username = user["username"]
        self.root_widget.set_active_nav("home")
        self.root_manager.current = "dashboard"
        if not self._file_drop_bound:
            Window.bind(on_dropfile=self._on_file_drop)
            self._file_drop_bound = True
        self.refresh_payments()
        if expires_at is not None:
            self._schedule_remembered_expiration(expires_at)
        if not self._ensure_tray_icon():
            Clock.schedule_once(
                lambda *_: self._show_message(
                    "System tray unavailable",
                    self._tray_error or "The app could not create its tray icon.",
                ),
                0,
            )

    def _schedule_remembered_expiration(self, expires_at):
        if self._remember_expiration_event is not None:
            self._remember_expiration_event.cancel()
        seconds_left = max(
            0,
            (expires_at - datetime.now(timezone.utc)).total_seconds(),
        )
        self._remember_expiration_event = Clock.schedule_once(
            self._expire_remembered_session,
            seconds_left,
        )

    def _expire_remembered_session(self, *_):
        if not self._remembered_token:
            return
        if self._sending_ids or self._batch_running:
            self._remember_expiration_event = Clock.schedule_once(
                self._expire_remembered_session,
                60,
            )
            return
        if not self.logout():
            self._remember_expiration_event = Clock.schedule_once(
                self._expire_remembered_session,
                60,
            )
            return
        self.auth_widget.message = "Remembered sign-in expired. Please sign in again."
        self.auth_widget.message_color = COLORS["orange"]
        self._restore_window()

    def _ensure_tray_icon(self):
        if self._tray_icon is not None:
            return True
        try:
            import pystray
            from PIL import Image

            tray_image = Image.open(self.icon).convert("RGBA")
            tray_image.thumbnail((64, 64))
            menu = pystray.Menu(
                pystray.MenuItem(
                    "Open Flexi Pay",
                    self._restore_from_tray,
                    default=True,
                ),
                pystray.MenuItem("Exit", self._exit_from_tray),
            )
            icon = pystray.Icon("FlexiPay", tray_image, "Flexi Pay", menu)
            icon.run_detached()
            self._tray_icon = icon
        except (ImportError, OSError, RuntimeError) as error:
            self._tray_error = str(error)
            self._tray_icon = None
            return False
        self._tray_error = ""
        return True

    def _on_window_close(self, *_):
        if (
            self._exit_requested
            or self.store is None
            or not self.store.is_authenticated
        ):
            return False
        if not self._ensure_tray_icon():
            self._show_message(
                "System tray unavailable",
                self._tray_error or "The app could not create its tray icon.",
            )
            return True
        Window.hide()
        return True

    def _restore_from_tray(self, *_):
        Clock.schedule_once(lambda *_: self._restore_window(), 0)

    def _restore_window(self):
        Window.show()
        Window.maximize()

    def _check_for_updates(self, *_args, manual=False):
        if not getattr(sys, "frozen", False):
            self._update_status = (
                "Automatic updates are available in the installed Windows app."
            )
            if manual:
                self._show_message(
                    "Updates unavailable",
                    "Install the packaged Windows app to use automatic updates.",
                )
            return
        if self._update_check_in_progress:
            if manual:
                self._show_message(
                    "Update check in progress",
                    "Flexi Pay is already checking for updates.",
                )
            return

        self._update_check_in_progress = True
        self._update_status = "Checking GitHub Releases..."

        def check_and_download():
            try:
                update = find_latest_update(__version__)
                installer_path = (
                    download_installer(
                        update,
                        app_data_directory() / "updates",
                    )
                    if update is not None
                    else None
                )
                error_message = ""
            except (UpdateError, OSError) as error:
                update = None
                installer_path = None
                error_message = str(error)
            Clock.schedule_once(
                lambda *_: self._finish_update_check(
                    update,
                    installer_path,
                    error_message,
                    manual,
                ),
                0,
            )

        threading.Thread(
            target=check_and_download,
            name="FlexiPayUpdateCheck",
            daemon=True,
        ).start()

    def check_for_updates(self):
        self._check_for_updates(manual=True)

    def _finish_update_check(self, update, installer_path, error_message, manual):
        self._update_check_in_progress = False
        if error_message:
            self._update_status = error_message
            if manual:
                self._show_message("Update check failed", error_message)
            self._schedule_next_update_check()
            return
        if update is None:
            self._update_status = f"Flexi Pay v{__version__} is up to date."
            if manual:
                self._show_message("No updates available", self._update_status)
            self._schedule_next_update_check()
            return

        self._update_status = (
            f"Version {update.version} is available; verified installer downloaded."
        )
        self._show_update_dialog(update, installer_path)

    def _schedule_next_update_check(self):
        Clock.schedule_once(self._check_for_updates, 24 * 60 * 60)

    def _show_update_dialog(self, update, installer_path):
        dialog = None
        install_button = MDButton(
            MDButtonText(text="Install and restart"),
            style="filled",
            theme_bg_color="Custom",
            md_bg_color=COLORS["navy"],
            theme_width="Custom",
            size_hint_x=None,
            width=dp(170),
        )
        install_button.bind(
            on_release=lambda *_: self._install_downloaded_update(
                update,
                installer_path,
                dialog,
            )
        )
        later_button = MDButton(
            MDButtonText(text="Later"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(90),
        )
        later_button.bind(on_release=lambda *_: dialog.dismiss())
        notes = update.notes.strip()
        if len(notes) > 800:
            notes = notes[:797].rstrip() + "..."
        supporting_text = (
            f"Version {update.version} is ready. The installer was downloaded "
            "and its SHA-256 digest verified.\n\n"
            f"{notes or 'No release notes were provided.'}"
        )
        dialog = MDDialog(
            MDDialogHeadlineText(text="Flexi Pay update available"),
            MDDialogSupportingText(text=supporting_text),
            MDDialogButtonContainer(
                Widget(),
                later_button,
                install_button,
            ),
        )
        dialog.open()

    def _install_downloaded_update(self, update, installer_path, dialog):
        updates_directory = (app_data_directory() / "updates").resolve()
        installer_path = Path(installer_path).resolve()
        if (
            not getattr(sys, "frozen", False)
            or not installer_path.is_relative_to(updates_directory)
            or not installer_path.is_file()
        ):
            dialog.dismiss()
            self._show_message(
                "Could not install update",
                "The verified installer is no longer available. Check for updates "
                "again and retry.",
            )
            return
        try:
            subprocess.Popen(
                [str(installer_path), "/SILENT", "/NORESTART"],
                close_fds=True,
            )
        except OSError as error:
            dialog.dismiss()
            self._show_message(
                "Could not start the installer",
                f"Version {update.version} was downloaded, but Windows could not "
                f"start the installer: {error}",
            )
            return
        dialog.dismiss()
        self._exit_requested = True
        Clock.schedule_once(lambda *_: self.stop(), 0)

    def _exit_from_tray(self, *_):
        self._exit_requested = True
        Clock.schedule_once(lambda *_: self.stop(), 0)

    def on_stop(self):
        tray_icon = getattr(self, "_tray_icon", None)
        if tray_icon is not None:
            tray_icon.stop()

    def submit_auth(self):
        ids = self.auth_widget.ids
        username = ids.auth_username.text.strip()
        password = ids.auth_password.text
        remember_me = ids.remember_me_checkbox.active
        try:
            if self.auth_widget.auth_mode == "signup":
                if password != ids.auth_password_confirm.text:
                    raise AuthenticationError("The passwords do not match.")
                user = self.store.create_user(username, password)
                self.auth_widget.has_users = True
            else:
                user = self.store.authenticate(username, password)
        except AuthenticationError as error:
            self.auth_widget.message = str(error)
            self.auth_widget.message_color = COLORS["red"]
            ids.auth_password.text = ""
            ids.auth_password_confirm.text = ""
            return
        except sqlite3.Error as error:
            self.auth_widget.message = f"Could not save account details: {error}"
            self.auth_widget.message_color = COLORS["red"]
            ids.auth_password.text = ""
            ids.auth_password_confirm.text = ""
            return

        try:
            expires_at = (
                self._save_remembered_session()
                if remember_me and self.auth_widget.auth_mode == "login"
                else None
            )
            if expires_at is None:
                self._remove_remembered_session()
        except (OSError, sqlite3.Error, ValueError) as error:
            self.store.logout()
            self.auth_widget.message = (
                f"Sign-in succeeded, but remember-me settings could not be saved: "
                f"{error}"
            )
            self.auth_widget.message_color = COLORS["red"]
            ids.auth_password.text = ""
            ids.auth_password_confirm.text = ""
            return

        ids.auth_password.text = ""
        ids.auth_password_confirm.text = ""
        self.auth_widget.message = ""
        self.auth_widget.message_color = COLORS["navy"]
        ids.remember_me_checkbox.active = False
        self._activate_user(user, expires_at=expires_at)

    def toggle_auth_mode(self):
        if not self.auth_widget.has_users:
            return
        self.auth_widget.auth_mode = (
            "login" if self.auth_widget.auth_mode == "signup" else "signup"
        )
        self.auth_widget.ids.remember_me_checkbox.active = False
        self.auth_widget.message = ""
        self.auth_widget.ids.auth_password.text = ""
        self.auth_widget.ids.auth_password_confirm.text = ""

    def logout(self):
        if self._sending_ids or self._batch_running:
            self._show_message(
                "SMS in progress",
                "Wait for the current SMS operation to finish before signing out.",
            )
            return False
        try:
            self._remove_remembered_session()
        except (OSError, sqlite3.Error) as error:
            self._show_message("Could not sign out", str(error))
            return False
        if self._remember_expiration_event is not None:
            self._remember_expiration_event.cancel()
            self._remember_expiration_event = None
        self.store.logout()
        self.selected_payment_ids.clear()
        self.current_page_ids = []
        self.status_filter = ""
        self.page = 0
        self.root_widget.status_filter = ""
        self.root_widget.selected_count = 0
        self.root_widget.ids.search_input.text = ""
        self.root_widget.current_username = ""
        self.root_widget.set_active_nav("home")
        self.root_manager.current = "auth"
        self.auth_widget.auth_mode = "login"
        self.auth_widget.message = ""
        for field_id in (
            "auth_username",
            "auth_password",
            "auth_password_confirm",
        ):
            self.auth_widget.ids[field_id].text = ""
        self.auth_widget.ids.remember_me_checkbox.active = False
        return True

    def select_navigation(self, section):
        if section not in {"home", "payments", "sms", "clients", "account"}:
            raise ValueError(f"Unknown navigation section: {section}")

        self.root_widget.set_active_nav(section)
        ids = self.root_widget.ids
        if section == "home":
            ids.search_input.text = ""
            self.page = 0
            self.set_status_filter("")
            ids.payment_form_scroll.scroll_y = 1
            ids.payments_scroll.scroll_y = 1
        elif section == "payments":
            self.page = 0
            ids.payments_scroll.scroll_y = 1
            self.refresh_payments()
        elif section == "sms":
            self.set_status_filter("pending")
            ids.payments_scroll.scroll_y = 1
        elif section == "clients":
            self.contacts_page = 0
            self.refresh_contacts()
        else:
            self._show_account_dialog()

    def _show_account_dialog(self):
        dialog = None

        def export_as(file_format):
            dialog.dismiss()
            self.export_account_data(file_format)

        csv_button = MDButton(
            MDButtonText(text="Export CSV"),
            style="outlined",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(112),
        )
        csv_button.bind(on_release=lambda *_: export_as("csv"))
        sql_button = MDButton(
            MDButtonText(text="Export SQL"),
            style="outlined",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(112),
        )
        sql_button.bind(on_release=lambda *_: export_as("sql"))
        close_button = MDButton(
            MDButtonText(text="Close"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(88),
        )
        close_button.bind(on_release=lambda *_: dialog.dismiss())
        dialog = MDDialog(
            MDDialogHeadlineText(text="Account"),
            MDDialogSupportingText(
                text=(
                    f"Signed in as {self.root_widget.current_username}. "
                    "Exports contain only this account's client and payment data.\n"
                    f"{self._update_status}"
                )
            ),
            MDDialogButtonContainer(
                Widget(),
                csv_button,
                sql_button,
                close_button,
            ),
        )
        dialog.open()

    def export_account_data(self, file_format):
        if file_format not in {"csv", "sql"}:
            raise ValueError(f"Unsupported account export format: {file_format}")
        try:
            import tkinter
            from tkinter import filedialog
        except ImportError as error:
            self._show_message("File picker unavailable", str(error))
            return

        extension = file_format
        title = "CSV data" if file_format == "csv" else "SQL database"
        root = None
        try:
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected_path = filedialog.asksaveasfilename(
                title=f"Export account data as {title}",
                initialdir=str(Path.home()),
                initialfile=f"flexipay-account-{date.today().isoformat()}.{extension}",
                defaultextension=f".{extension}",
                filetypes=[(f"{extension.upper()} files", f"*.{extension}")],
            )
        except tkinter.TclError as error:
            self._show_message("Could not open file picker", str(error))
            return
        finally:
            if root is not None:
                root.destroy()

        if not selected_path:
            return
        try:
            exported_path = (
                self.store.export_account_csv(selected_path)
                if file_format == "csv"
                else self.store.export_account_sql(selected_path)
            )
        except (OSError, sqlite3.Error) as error:
            self._show_message("Export failed", str(error))
            return
        self._show_message(
            "Export complete",
            f"Saved this account's data to:\n{exported_path}",
        )

    def _load_template(self):
        path = app_data_directory() / "settings.json"
        try:
            settings_data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return os.environ.get("FLEXIPAY_SMS_TEMPLATE", DEFAULT_TEMPLATE)
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Could not read local app settings: {error}") from error
        if not isinstance(settings_data, dict):
            raise RuntimeError("The local app settings file must contain a JSON object.")
        return settings_data.get(
            "sms_template",
            os.environ.get("FLEXIPAY_SMS_TEMPLATE", DEFAULT_TEMPLATE),
        )

    def _load_sms_config(self):
        try:
            self.config = load_sms_pop_config(
                credentials_path=self.sms_pop_credentials_path
            )
        except SmsPopError as error:
            self.config = None
            self.config_error = str(error)
        else:
            self.config_error = ""

    @staticmethod
    def _format_sent_at(value):
        if not value:
            return ""
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.strftime("%b %d, %Y %H:%M")
        except ValueError:
            return str(value)

    def refresh_payments(self, *_):
        if not hasattr(self, "root_widget"):
            return
        counts = self.store.counts()
        self.root_widget.clients_count = str(counts["clients"])
        self.root_widget.payments_count = str(counts["payments"])
        self.root_widget.pending_count = str(counts["pending"])
        self.search_text = self.root_widget.ids.search_input.text.strip()
        total_matching = self.store.count_payments(
            self.search_text,
            status_filter=self.status_filter,
        )
        total_pages = max(1, (total_matching + self.page_size - 1) // self.page_size)
        if self.page >= total_pages:
            self.page = total_pages - 1
        results = self.store.list_payments(
            self.search_text,
            limit=self.page_size,
            offset=self.page * self.page_size,
            status_filter=self.status_filter,
        )
        payment_list = self.root_widget.ids.payments_list
        payment_list.clear_widgets()
        empty_state = self.root_widget.ids.empty_state
        empty_state.height = dp(42) if not results else 0
        empty_state.opacity = 1 if not results else 0
        self.current_page_ids = []
        for payment in results:
            payment["display_amount"] = (
                f"{payment.get('currency') or 'USD'} "
                f"{Decimal(payment['amount_paid']):,.2f}"
            ).strip()
            payment["display_phone_number"] = format_phone_number_for_display(
                payment.get("phone_number")
            )
            payment["display_sent_at"] = self._format_sent_at(
                payment.get("sms_sent_at")
            )
            self.current_page_ids.append(payment["id"])
            payment_list.add_widget(
                PaymentRow(
                    payment=payment,
                    selected=payment["id"] in self.selected_payment_ids,
                    app_ref=self,
                )
            )
        self.root_widget.selected_count = len(self.selected_payment_ids)
        self.root_widget.page_note = f"Page {self.page + 1} of {total_pages}"
        selected_note = (
            f" | {len(self.selected_payment_ids)} selected"
            if self.selected_payment_ids
            else ""
        )
        self.root_widget.result_note = (
            f"Showing {len(results)} of {total_matching} payment record(s){selected_note}"
        )

    def set_status_filter(self, status_value):
        self.status_filter = status_value
        self.root_widget.status_filter = status_value
        self.page = 0
        self.refresh_payments()

    def set_payment_selected(self, payment_id, active):
        if payment_id is None:
            return
        if active:
            self.selected_payment_ids.add(payment_id)
        else:
            self.selected_payment_ids.discard(payment_id)
        self.root_widget.selected_count = len(self.selected_payment_ids)
        for row in self.root_widget.ids.payments_list.children:
            if getattr(row, "payment", {}).get("id") == payment_id:
                row.selected = bool(active)
        total_matching = self.store.count_payments(
            self.search_text,
            status_filter=self.status_filter,
        )
        selected_note = (
            f" | {len(self.selected_payment_ids)} selected"
            if self.selected_payment_ids
            else ""
        )
        self.root_widget.result_note = (
            f"Showing {len(self.current_page_ids)} of {total_matching} payment record(s){selected_note}"
        )

    def select_all_matching_payments(self):
        matching_ids = self.store.list_payment_ids(
            self.search_text,
            status_filter=self.status_filter,
        )
        self.selected_payment_ids.update(matching_ids)
        self.refresh_payments()

    def select_page_payments(self):
        if not self.current_page_ids:
            return
        self.selected_payment_ids.update(self.current_page_ids)
        self.refresh_payments()

    def clear_selected_payments(self):
        if not self.selected_payment_ids:
            return
        self.selected_payment_ids.clear()
        self.refresh_payments()

    def delete_selected_payments(self):
        selected_ids = set(self.selected_payment_ids)
        if not selected_ids:
            return
        self._confirm(
            "Delete selected payment records",
            (
                f"Permanently delete {len(selected_ids)} selected payment record(s)? "
                "Client contact details and saved batch snapshots will be kept."
            ),
            lambda: self._delete_selected_payments(selected_ids),
            accept_text="Delete",
        )

    def _delete_selected_payments(self, selected_ids):
        try:
            deleted_count = self.store.delete_payments(selected_ids)
        except (sqlite3.Error, ValueError) as error:
            self._show_message("Could not delete records", str(error))
            return
        self.selected_payment_ids.difference_update(selected_ids)
        self.page = 0
        self.refresh_payments()
        self._show_message(
            "Records deleted",
            f"Deleted {deleted_count} payment record(s).",
        )

    def search_payments(self, _text):
        self.page = 0
        self._search_trigger()

    def _refresh_search(self, *_):
        self.refresh_payments()

    def search_contacts(self, _text):
        self.contacts_page = 0
        self.refresh_contacts()

    def refresh_contacts(self):
        if not hasattr(self, "root_widget") or not self.store:
            return
        ids = self.root_widget.ids
        query = ids.contacts_search.text.strip()
        total = self.store.count_clients(query)
        offset = self.contacts_page * self.contacts_page_size
        contacts = self.store.list_clients(
            query,
            limit=self.contacts_page_size,
            offset=offset,
        )
        contact_list = ids.contacts_list
        contact_list.clear_widgets()
        for contact in contacts:
            contact["display_phone_number"] = format_phone_number_for_display(
                contact.get("phone_number")
            )
            contact_list.add_widget(ContactRow(contact=contact, app_ref=self))
        total_pages = max(1, (total + self.contacts_page_size - 1) // self.contacts_page_size)
        ids.contacts_page_note.text = (
            f"{len(contacts)} of {total} contact(s) | "
            f"Page {self.contacts_page + 1} of {total_pages}"
        )
        ids.contacts_previous.disabled = self.contacts_page == 0
        ids.contacts_next.disabled = self.contacts_page + 1 >= total_pages

    def change_contacts_page(self, amount):
        next_page = self.contacts_page + amount
        if next_page < 0:
            return
        total = self.store.count_clients(
            self.root_widget.ids.contacts_search.text.strip()
        )
        total_pages = max(1, (total + self.contacts_page_size - 1) // self.contacts_page_size)
        if next_page >= total_pages:
            return
        self.contacts_page = next_page
        self.refresh_contacts()

    def toggle_contact_consent(self, contact):
        new_consent = not bool(contact.get("sms_consent"))
        prompt = (
            "Record that this client has agreed to SMS notifications?"
            if new_consent
            else "Revoke SMS consent? Future messages will be blocked."
        )

        def save_consent():
            try:
                self.store.save_consent(contact["id"], new_consent)
            except sqlite3.Error as error:
                self._show_message("Could not update SMS consent", str(error))
                return
            self.refresh_contacts()
            self.refresh_payments()

        self._confirm(
            "Update SMS consent",
            prompt,
            save_consent,
            accept_text="Confirm",
        )

    def change_page(self, amount):
        new_page = self.page + amount
        if new_page < 0:
            return
        if amount > 0:
            results = self.store.list_payments(
                self.search_text,
                limit=1,
                offset=new_page * self.page_size,
                status_filter=self.status_filter,
            )
            if not results:
                return
        self.page = new_page
        self.refresh_payments()

    def add_payment(self):
        ids = self.root_widget.ids
        values = {
            key: ids[widget_id].text.strip()
            for key, widget_id in self.field_ids.items()
        }
        try:
            if not values["client_name"]:
                raise ValueError("Enter the client's name.")
            if not values["phone_number"]:
                raise ValueError("Enter the client's phone number.")
            amount = Decimal(values["amount_paid"].replace(",", ""))
            if (
                not amount.is_finite()
                or amount <= 0
                or amount.as_tuple().exponent < -2
                or amount.adjusted() > 9
            ):
                raise ValueError(
                    "Enter a positive amount with at most two decimal places."
                )
            phone = re.sub(r"[\s().-]", "", values["phone_number"])
            digits = phone[1:] if phone.startswith("+") else phone
            if not digits.isdigit() or not 7 <= len(digits) <= 15:
                raise ValueError("Enter a valid phone number.")
            payment_date = date.fromisoformat(values["payment_date"])
            record = {
                "client_name": values["client_name"],
                "phone_number": phone,
                "account_number": values["account_number"],
                "amount_paid": amount.quantize(Decimal("0.01")),
                "currency": "USD",
                "payment_date": payment_date,
                "transaction_reference": values["transaction_reference"],
                "payment_method": values["payment_method"],
                "sms_consent": True if ids.consent_checkbox.active else None,
                "additional_fields": {},
            }
            if (
                len(record["client_name"]) > 200
                or len(record["account_number"]) > 100
                or len(record["transaction_reference"]) > 100
                or len(record["payment_method"]) > 100
            ):
                raise ValueError(
                    "A client, account, reference, or method field is too long."
                )
            self.store.record_payment(record)
        except (InvalidOperation, ValueError) as error:
            self.root_widget.form_error = (
                str(error) or "Enter a valid payment amount."
            )
            self.root_widget.form_error_color = COLORS["red"]
            return
        except sqlite3.Error as error:
            self.root_widget.form_error = f"Could not save payment: {error}"
            self.root_widget.form_error_color = COLORS["red"]
            return

        for widget_id in self.field_ids.values():
            ids[widget_id].text = ""
        ids.payment_date.text = date.today().isoformat()
        ids.consent_checkbox.active = False
        self.root_widget.form_error = "Payment saved."
        self.root_widget.form_error_color = COLORS["navy"]
        self.page = 0
        self.refresh_payments()

    def toggle_consent(self, payment):
        new_consent = not payment["sms_consent"]
        question = (
            "Record that this client has agreed to SMS notifications?"
            if new_consent
            else "Revoke SMS consent? Future messages will be blocked."
        )
        self._confirm(
            "Update SMS consent",
            question,
            lambda: self._save_consent(payment, new_consent),
            accept_text="Confirm",
        )

    def _save_consent(self, payment, consent):
        self.store.save_consent(payment["client_id"], consent)
        self.refresh_payments()

    def request_send(self, payment):
        if not payment["sms_consent"]:
            self._show_message(
                "Consent required",
                "Record the client's consent before sending SMS.",
            )
            return
        is_resend = payment["sms_status"] == "sent"
        message = (
            "This receipt was already sent. Send it again? SMSPoP may charge another credit."
            if is_resend
            else "Send this payment receipt by SMS? SMSPoP may charge account credits."
        )
        self._confirm(
            "Confirm SMS resend" if is_resend else "Confirm SMS",
            message,
            lambda: self._start_send(payment, is_resend),
            accept_text="Resend" if is_resend else "Send",
        )

    def _start_send(self, payment, is_resend):
        if not self.config:
            self._load_sms_config()
        if not self.config:
            self._show_message("SMSPoP not configured", self.config_error)
            return
        if not self.store.claim_sms(payment["id"], resend=is_resend):
            self._show_message(
                "Could not start SMS",
                "This receipt is already being processed or the client has not consented.",
            )
            self.refresh_payments()
            return
        self._sending_ids.add(payment["id"])
        self.refresh_payments()

        def send_in_background():
            current = self.store.get_payment(payment["id"])
            try:
                message = render_receipt(current, self.template)
                result = send_message(
                    self.config,
                    current["phone_number"],
                    message,
                    f"Flexi Pay receipt {payment['id']}",
                )
            except SmsPopError as error:
                self.store.fail_sms(payment["id"], error, resend=is_resend)
                Clock.schedule_once(
                    lambda _, detail=str(error): self._send_finished(
                        payment["id"],
                        False,
                        detail,
                        is_resend,
                    ),
                    0,
                )
            else:
                self.store.complete_sms(
                    payment["id"],
                    result.message,
                    result.message_id,
                )
                Clock.schedule_once(
                    lambda _, message_id=result.message_id: self._send_finished(
                        payment["id"],
                        True,
                        message_id,
                        is_resend,
                    ),
                    0,
                )

        threading.Thread(target=send_in_background, daemon=True).start()

    def _send_finished(self, payment_id, success, detail, is_resend):
        self._sending_ids.discard(payment_id)
        self.refresh_payments()
        if success:
            action = "resent" if is_resend else "sent"
            message = f"Receipt {action}. SMSPoP accepted the message."
            if detail:
                message += f"\nMessage ID: {detail}"
            message += "\nProvider acceptance does not confirm handset delivery."
            self._show_message("SMS accepted", message)
        else:
            label = "SMS resend failed" if is_resend else "SMS was not sent"
            self._show_message(label, detail)

    def show_sms_settings(self):
        self._load_sms_config()
        credentials_path = self.sms_pop_credentials_path
        api_key_field = MDTextField(
            MDTextFieldHintText(text="SMSPoP API key"),
            mode="outlined",
            multiline=False,
            password=True,
            size_hint_y=None,
            height=dp(56),
        )
        sender_id_field = MDTextField(
            MDTextFieldHintText(text="Approved sender ID"),
            mode="outlined",
            multiline=False,
            text=self.config.sender_id if self.config else "",
            size_hint_y=None,
            height=dp(56),
        )
        error_label = MDLabel(
            text=self.config_error,
            theme_text_color="Custom",
            text_color=COLORS["red"],
            size_hint_y=None,
            height=dp(28),
        )
        content = MDDialogContentContainer(
            api_key_field,
            sender_id_field,
            error_label,
            orientation="vertical",
            size_hint_y=None,
            height=dp(180),
            spacing=dp(8),
            padding=(dp(24), dp(8), dp(24), dp(8)),
        )
        dialog = None

        def save_credentials(*_):
            current_key = self.config.api_key if self.config else ""
            try:
                save_sms_pop_credentials(
                    credentials_path,
                    api_key_field.text.strip() or current_key,
                    sender_id_field.text,
                )
            except SmsPopError as error:
                error_label.text = str(error)
                return
            except OSError as error:
                error_label.text = f"Could not save SMSPoP settings: {error}"
                return
            dialog.dismiss()
            self._load_sms_config()
            self._show_message(
                "SMSPoP settings saved",
                "The credentials are encrypted for this Windows user and are "
                "ready for SMS receipts.",
            )

        def forget_credentials(*_):
            try:
                clear_saved_sms_pop_credentials(credentials_path)
            except SmsPopError as error:
                error_label.text = str(error)
                return
            dialog.dismiss()
            self._load_sms_config()
            self._show_message(
                "Saved credentials removed",
                "SMSPoP will use environment or .env credentials if configured.",
            )

        cancel_button = MDButton(
            MDButtonText(text="Cancel"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(82),
        )
        cancel_button.bind(on_release=lambda *_: dialog.dismiss())
        forget_button = MDButton(
            MDButtonText(text="Forget saved"),
            style="outlined",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(118),
        )
        forget_button.bind(on_release=forget_credentials)
        save_button = MDButton(
            MDButtonText(text="Save credentials"),
            style="filled",
            theme_bg_color="Custom",
            md_bg_color=COLORS["navy"],
            theme_width="Custom",
            size_hint_x=None,
            width=dp(144),
        )
        save_button.bind(on_release=save_credentials)
        dialog = MDDialog(
            MDDialogHeadlineText(text="SMSPoP settings"),
            MDDialogSupportingText(
                text=(
                    "Enter your API key and approved sender ID. The API key is "
                    "hidden while typing and saved encrypted for this Windows user. "
                    "Leave the key blank to keep the current one."
                )
            ),
            content,
            MDDialogButtonContainer(
                Widget(),
                cancel_button,
                forget_button,
                save_button,
            ),
        )
        dialog.open()

    def show_extra_fields(self, payment):
        fields = payment.get("additional_fields") or {}
        if not fields:
            return
        lines = [f"{key}: {value}" for key, value in fields.items()]
        self._show_message(
            f"Extra fields — {payment.get('full_name', '')}",
            "\n".join(lines),
        )

    def show_template_editor(self):
        field = MDTextField(
            MDTextFieldHintText(text="Receipt message"),
            mode="outlined",
            text=self.template,
            multiline=True,
            size_hint_y=None,
            height=dp(170),
        )
        reset_button = MDButton(
            MDButtonText(text="Reset default"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(135),
        )
        save_button = MDButton(
            MDButtonText(text="Save template"),
            style="filled",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(150),
        )
        cancel_button = MDButton(
            MDButtonText(text="Cancel"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(110),
        )
        dialog = MDDialog(
            MDDialogHeadlineText(text="Receipt message template"),
            MDDialogSupportingText(
                text=(
                    "Placeholders: $name, $amount, $currency, $payment_date, "
                    "$account_number, $transaction_reference, "
                    "$payment_method, $phone_number, plus extra CSV columns "
                    "(e.g. loan_balance -> $loan_balance)."
                )
            ),
            MDDialogContentContainer(field, orientation="vertical"),
            MDDialogButtonContainer(
                reset_button,
                Widget(),
                cancel_button,
                save_button,
                spacing=dp(8),
            ),
        )
        reset_button.bind(on_release=lambda *_: setattr(field, "text", DEFAULT_TEMPLATE))
        cancel_button.bind(on_release=lambda *_: dialog.dismiss())
        save_button.bind(
            on_release=lambda *_: self._save_template(field.text, dialog)
        )
        dialog.open()

    def _save_template(self, template, popup):
        if not template.strip():
            self._show_message("Invalid template", "The receipt template cannot be empty.")
            return
        settings_path = app_data_directory() / "settings.json"
        try:
            settings_path.write_text(
                json.dumps({"sms_template": template}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as error:
            self._show_message("Could not save template", str(error))
            return
        self.template = template
        popup.dismiss()
        self._show_message("Template saved", "The receipt template was saved locally.")

    def show_csv_picker(self):
        try:
            import tkinter
            from tkinter import filedialog
        except ImportError as error:
            self._show_message("File picker unavailable", str(error))
            return

        root = None
        try:
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected_path = filedialog.askopenfilename(
                title="Select payment CSV",
                initialdir=str(Path.home()),
                filetypes=[("CSV files", "*.csv")],
            )
        except tkinter.TclError as error:
            self._show_message("Could not open file picker", str(error))
            return
        finally:
            if root is not None:
                root.destroy()

        if selected_path:
            self._import_csv_path(selected_path)

    def save_csv_template(self):
        try:
            import tkinter
            from tkinter import filedialog
        except ImportError as error:
            self._show_message("File picker unavailable", str(error))
            return

        root = None
        try:
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            selected_path = filedialog.asksaveasfilename(
                title="Save CSV header template",
                initialdir=str(Path.home()),
                initialfile="flexipay-payments-template.csv",
                defaultextension=".csv",
                filetypes=[("CSV files", "*.csv")],
            )
        except tkinter.TclError as error:
            self._show_message("Could not open file picker", str(error))
            return
        finally:
            if root is not None:
                root.destroy()

        if selected_path:
            try:
                saved = write_csv_template(selected_path)
            except OSError as error:
                self._show_message("Could not save template", str(error))
                return
            self._show_message(
                "CSV template saved",
                f"Saved Flexi Pay CSV header template to:\n{saved}",
            )

    def _on_file_drop(self, _window, file_path):
        if not self.store.is_authenticated:
            return
        selected_path = os.fsdecode(file_path)
        if Path(selected_path).suffix.casefold() != ".csv":
            self._show_message("Unsupported file", "Drop a .csv file to import payments.")
            return
        self._import_csv_path(selected_path)

    def _import_csv_path(self, selected_path):
        try:
            records = parse_csv(selected_path)
            self.store.import_payments(records)
        except (CsvImportError, OSError, ValueError, sqlite3.Error) as error:
            self._show_message("CSV not imported", str(error))
            return
        self.page = 0
        self.refresh_payments()
        self._show_message("CSV imported", f"Imported {len(records)} payment record(s).")

    def show_create_named_batch_dialog(self):
        state = {"records": None, "path": ""}
        name_field = MDTextField(
            MDTextFieldHintText(text="Batch name"),
            mode="outlined",
            multiline=False,
            size_hint_y=None,
            height=dp(56),
        )
        message_field = MDTextField(
            MDTextFieldHintText(
                text="Message template ($name, $amount, $payment_date, ...)"
            ),
            mode="outlined",
            text=self.template,
            multiline=True,
            size_hint_y=None,
            height=dp(150),
        )
        file_label = MDLabel(
            text="No CSV selected",
            theme_text_color="Secondary",
            size_hint_y=None,
            height=dp(30),
            max_lines=1,
            shorten=True,
        )
        error_label = MDLabel(
            text="",
            theme_text_color="Custom",
            text_color=COLORS["red"],
            size_hint_y=None,
            height=dp(44),
        )
        choose_button = MDButton(
            MDButtonText(text="Choose CSV"),
            style="outlined",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(128),
        )
        content = MDDialogContentContainer(
            name_field,
            message_field,
            choose_button,
            file_label,
            error_label,
            orientation="vertical",
            size_hint_y=None,
            height=dp(360),
            spacing=dp(8),
            padding=(dp(24), dp(8), dp(24), dp(8)),
        )
        dialog = None

        def choose_csv(*_):
            try:
                import tkinter
                from tkinter import filedialog
            except ImportError as error:
                error_label.text = f"File picker unavailable: {error}"
                return

            root = None
            try:
                root = tkinter.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                selected_path = filedialog.askopenfilename(
                    title="Select CSV for named SMS batch",
                    initialdir=str(Path.home()),
                    filetypes=[("CSV files", "*.csv")],
                )
            except tkinter.TclError as error:
                error_label.text = f"Could not open file picker: {error}"
                return
            finally:
                if root is not None:
                    root.destroy()
            if not selected_path:
                return
            try:
                records = parse_csv(selected_path)
            except (CsvImportError, OSError) as error:
                state["records"] = None
                state["path"] = ""
                file_label.text = "No CSV selected"
                error_label.text = str(error)
                return
            state["records"] = records
            state["path"] = selected_path
            file_label.text = (
                f"{Path(selected_path).name} — {len(records)} contact/payment row(s)"
            )
            error_label.text = ""

        choose_button.bind(on_release=choose_csv)
        cancel_button = MDButton(
            MDButtonText(text="Cancel"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(88),
        )
        cancel_button.bind(on_release=lambda *_: dialog.dismiss())
        create_button = MDButton(
            MDButtonText(text="Create batch"),
            style="filled",
            theme_bg_color="Custom",
            md_bg_color=COLORS["navy"],
            theme_width="Custom",
            size_hint_x=None,
            width=dp(132),
        )

        def create_batch(*_):
            records = state["records"]
            if not name_field.text.strip():
                error_label.text = "Enter a name for this batch."
                return
            if not records:
                error_label.text = "Choose a valid CSV file first."
                return
            if len(message_field.text) > 2000:
                error_label.text = "The SMS template must be 2,000 characters or fewer."
                return
            messages = []
            try:
                for record in records:
                    message_payment = {
                        "full_name": record["client_name"],
                        "phone_number": record["phone_number"],
                        "account_number": record["account_number"],
                        "amount_paid": record["amount_paid"],
                        "currency": "USD",
                        "payment_date": str(record["payment_date"]),
                        "transaction_reference": record["transaction_reference"],
                        "payment_method": record["payment_method"],
                        "additional_fields": record["additional_fields"],
                    }
                    messages.append(
                        render_receipt(message_payment, message_field.text)
                    )
                batch_id = self.store.create_named_sms_batch(
                    name_field.text,
                    message_field.text,
                    records,
                    messages,
                )
            except (CsvImportError, OSError, ValueError, sqlite3.Error, SmsPopError) as error:
                error_label.text = f"Batch was not created: {error}"
                return
            dialog.dismiss()
            self.page = 0
            self.refresh_payments()
            self.refresh_contacts()
            self._show_message(
                "Batch saved",
                f"Saved {len(records)} recipients as “{name_field.text.strip()}”. "
                "Their contacts are searchable in All contacts. Open Saved batches "
                f"to inspect, send, or resend this exact batch (ID {batch_id}).",
            )

        create_button.bind(on_release=create_batch)
        dialog = MDDialog(
            MDDialogHeadlineText(text="Create named SMS batch"),
            MDDialogSupportingText(
                text=(
                    "Upload a payment CSV. Each row is saved as a payment and a "
                    "searchable contact, and its rendered message is kept for resend. "
                    "Only rows with recorded SMS consent can be sent."
                )
            ),
            content,
            MDDialogButtonContainer(
                Widget(),
                cancel_button,
                create_button,
                spacing=dp(8),
            ),
        )
        dialog.open()

    def show_named_sms_batches(self):
        try:
            batches = self.store.list_named_sms_batches()
        except sqlite3.Error as error:
            self._show_message("Could not load saved batches", str(error))
            return
        rows = MDBoxLayout(
            orientation="vertical",
            spacing=dp(8),
            size_hint_y=None,
        )
        rows.bind(minimum_height=rows.setter("height"))
        for batch in batches:
            row = MDCard(
                style="outlined",
                theme_bg_color="Custom",
                md_bg_color=(1, 1, 1, 1),
                theme_line_color="Custom",
                line_color=(0.710, 0.718, 0.800, 1),
                size_hint_y=None,
                height=dp(86),
                padding=dp(8),
                spacing=dp(6),
            )
            details = MDBoxLayout(orientation="vertical", spacing=dp(2))
            details.add_widget(
                MDLabel(
                    text=batch["batch_name"],
                    bold=True,
                    max_lines=1,
                    shorten=True,
                )
            )
            details.add_widget(
                MDLabel(
                    text=(
                        f"{batch['recipient_count']} recipients | "
                        f"Sent: {batch['sent_count'] or 0} | "
                        f"Failed: {batch['failed_count'] or 0}\n"
                        f"Created: {batch['created_at']}"
                    ),
                    theme_text_color="Secondary",
                    font_size="11sp",
                    max_lines=2,
                )
            )
            row.add_widget(details)
            for label, callback, width in (
                (
                    "Details",
                    lambda batch_id=batch["id"]: self.show_named_batch_details(
                        batch_id
                    ),
                    dp(76),
                ),
                (
                    "Send again",
                    lambda batch_id=batch["id"]: self.send_named_sms_batch(
                        batch_id
                    ),
                    dp(102),
                ),
                (
                    "Delete",
                    lambda batch_id=batch["id"]: self.confirm_delete_named_batch(
                        batch_id
                    ),
                    dp(74),
                ),
            ):
                action = MDButton(
                    MDButtonText(text=label),
                    style="outlined" if label == "Delete" else "text",
                    theme_width="Custom",
                    size_hint_x=None,
                    width=width,
                )
                action.bind(
                    on_release=lambda *_args, fn=callback: (
                        dialog.dismiss(),
                        fn(),
                    )
                )
                row.add_widget(action)
            rows.add_widget(row)
        if not batches:
            rows.add_widget(
                MDLabel(
                    text="No named batches yet. Choose Create batch to upload a CSV.",
                    size_hint_y=None,
                    height=dp(54),
                )
            )
        scroll = MDScrollView(do_scroll_x=False)
        scroll.add_widget(rows)
        container = MDDialogContentContainer(
            scroll,
            orientation="vertical",
            size_hint_y=None,
            height=dp(480),
        )
        close_button = MDButton(
            MDButtonText(text="Close"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(84),
        )
        dialog = MDDialog(
            MDDialogHeadlineText(text="Saved batches"),
            MDDialogSupportingText(
                text="Saved recipient details and message snapshots stay available "
                "until you delete a batch."
            ),
            container,
            MDDialogButtonContainer(Widget(), close_button),
        )
        self._named_batches_dialog = dialog
        close_button.bind(on_release=lambda *_: dialog.dismiss())
        dialog.open()

    def show_named_batch_details(self, batch_id):
        try:
            batch = self.store.get_named_sms_batch(batch_id)
        except sqlite3.Error as error:
            self._show_message("Could not load batch details", str(error))
            return
        if batch is None:
            self._show_message("Batch not found", "This saved batch is unavailable.")
            return
        details = [
            f"{batch['batch_name']} — {len(batch['items'])} recipient(s)",
            "",
        ]
        for item in batch["items"][:100]:
            details.append(
                f"{item['full_name']} | {item['phone_number']} | "
                f"{'Consent recorded' if item['current_sms_consent'] else 'No current consent'} | "
                f"{item['sms_status']}"
            )
            details.append(f"Message: {item['message']}")
            details.append("")
        if len(batch["items"]) > 100:
            details.append(
                f"Showing the first 100 of {len(batch['items'])} saved recipients."
            )
        self._show_message("Saved batch details", "\n".join(details))

    def confirm_delete_named_batch(self, batch_id):
        try:
            batch = self.store.get_named_sms_batch(batch_id)
        except sqlite3.Error as error:
            self._show_message("Could not load batch details", str(error))
            return
        if batch is None:
            self._show_message("Batch not found", "This saved batch is unavailable.")
            return
        self._confirm(
            "Delete saved batch",
            (
                f"Delete “{batch['batch_name']}” and its saved recipient/message "
                "snapshots? The imported payment records and contacts will remain."
            ),
            lambda: self._delete_named_batch(batch_id, batch["batch_name"]),
            accept_text="Delete",
        )

    def _delete_named_batch(self, batch_id, batch_name):
        try:
            deleted = self.store.delete_named_sms_batch(batch_id)
        except sqlite3.Error as error:
            self._show_message("Could not delete batch", str(error))
            return
        if deleted:
            self._show_message("Batch deleted", f"Deleted “{batch_name}”.")
        else:
            self._show_message(
                "Could not delete batch",
                "The batch may be sending right now, or it is no longer available.",
            )

    def send_named_sms_batch(self, batch_id):
        if self._batch_running:
            self._show_message(
                "Batch already running",
                "Wait for the current batch send to finish before starting another.",
            )
            return
        try:
            batch = self.store.get_named_sms_batch(batch_id)
        except sqlite3.Error as error:
            self._show_message("Could not load saved batch", str(error))
            return
        if batch is None:
            self._show_message("Batch not found", "This saved batch is unavailable.")
            return
        if not self.config:
            self._load_sms_config()
        if not self.config:
            self._show_message("SMSPoP not configured", self.config_error)
            return

        eligible = []
        skipped_consent = 0
        skipped_phone = 0
        errors = []
        for item in batch["items"]:
            if not item["current_sms_consent"]:
                skipped_consent += 1
                continue
            try:
                phone_digits = normalize_zimbabwe_number(item["phone_number"])
            except SmsPopError as error:
                skipped_phone += 1
                if len(errors) < 5:
                    errors.append(f"{item['full_name']}: {error}")
                continue
            item["named_batch_item_id"] = item["id"]
            eligible.append(
                BatchItem(
                    payment=item,
                    phone_digits=phone_digits,
                    message=item["message"],
                )
            )
        if not eligible:
            self._show_message(
                "No eligible recipients",
                f"No recipients in “{batch['batch_name']}” currently have consent "
                f"and supported numbers. No consent: {skipped_consent}; "
                f"invalid/unsupported number: {skipped_phone}.",
            )
            return
        plan = BatchPlan(
            eligible=eligible,
            skipped_no_consent=skipped_consent,
            skipped_already_sent=0,
            skipped_sending=0,
            skipped_invalid_phone=skipped_phone,
            skipped_template_error=0,
            skipped_duplicate_phone=0,
            errors=errors,
        )
        self._confirm(
            "Send saved batch",
            (
                f"Send the saved messages for “{batch['batch_name']}” to "
                f"{len(eligible)} currently-consenting recipient(s)? This resends "
                "the exact saved messages and may use SMSPoP credits."
            ),
            lambda: self._start_batch_send(
                plan=plan,
                mode="custom",
                campaign_name=batch["batch_name"],
                template_used=batch["message_template"],
                include_sent=True,
                named_batch_id=batch_id,
            ),
            accept_text=f"Send {len(eligible)}",
        )

    def open_batch_sms_dialog(self):
        if self._batch_running:
            if self._batch_progress_dialog is not None:
                self._batch_progress_dialog.open()
            return

        state = {
            "scope": "selected" if self.selected_payment_ids else "pending",
            "mode": "receipt",
            "include_sent": False,
            "deduplicate": True,
            "plan": None,
        }

        container = MDBoxLayout(
            orientation="vertical",
            spacing=dp(12),
            size_hint_y=None,
            height=dp(470),
        )

        scope_label = MDLabel(
            text="1. Choose target payments",
            bold=True,
            size_hint_y=None,
            height=dp(24),
        )
        scope_row = MDBoxLayout(size_hint_y=None, height=dp(40), spacing=dp(6))
        scope_buttons = {}
        scope_options = [
            ("selected", f"Selected ({len(self.selected_payment_ids)})", dp(128)),
            ("pending", "Pending", dp(96)),
            ("unsent", "Pending + Failed", dp(148)),
            ("filtered", "All matching", dp(120)),
        ]
        for key, text, width in scope_options:
            btn = MDButton(
                MDButtonText(text=text),
                style="tonal",
                theme_bg_color="Custom",
                theme_width="Custom",
                size_hint_x=None,
                width=width,
            )
            if key == "selected" and not self.selected_payment_ids:
                btn.disabled = True
            scope_buttons[key] = btn
            scope_row.add_widget(btn)

        mode_label = MDLabel(
            text="2. Message type",
            bold=True,
            size_hint_y=None,
            height=dp(24),
        )
        mode_row = MDBoxLayout(size_hint_y=None, height=dp(40), spacing=dp(8))
        mode_buttons = {}
        for key, text, width in (
            ("receipt", "Payment receipts (template)", dp(215)),
            ("custom", "Custom batch message", dp(195)),
        ):
            btn = MDButton(
                MDButtonText(text=text),
                style="tonal",
                theme_bg_color="Custom",
                theme_width="Custom",
                size_hint_x=None,
                width=width,
            )
            mode_buttons[key] = btn
            mode_row.add_widget(btn)

        receipt_options_box = MDBoxLayout(size_hint_y=None, height=dp(40), spacing=dp(8))
        include_sent_cb = MDCheckbox(size_hint=(None, None), size=(dp(40), dp(40)))
        receipt_options_box.add_widget(include_sent_cb)
        receipt_options_box.add_widget(
            MDLabel(
                text="Include already-sent receipts (resend)",
                font_size="13sp",
            )
        )

        custom_box = MDBoxLayout(
            orientation="vertical",
            spacing=dp(8),
            size_hint_y=None,
            height=0,
            opacity=0,
            disabled=True,
        )
        campaign_name_field = MDTextField(
            MDTextFieldHintText(text="Campaign name"),
            mode="outlined",
            text="Flexi Pay batch notice",
            multiline=False,
            size_hint_y=None,
            height=dp(52),
        )
        custom_message_field = MDTextField(
            MDTextFieldHintText(
                text="Message (supports $name, $amount, $account_number, ...)"
            ),
            mode="outlined",
            multiline=True,
            size_hint_y=None,
            height=dp(110),
        )
        dedup_row = MDBoxLayout(size_hint_y=None, height=dp(36), spacing=dp(8))
        dedup_cb = MDCheckbox(
            active=True,
            size_hint=(None, None),
            size=(dp(36), dp(36)),
        )
        dedup_row.add_widget(dedup_cb)
        dedup_row.add_widget(
            MDLabel(
                text="One message per phone number (deduplicate)",
                font_size="13sp",
            )
        )
        custom_box.add_widget(campaign_name_field)
        custom_box.add_widget(custom_message_field)
        custom_box.add_widget(dedup_row)

        summary_card = MDCard(
            style="outlined",
            theme_bg_color="Custom",
            md_bg_color=(0.949, 0.961, 0.918, 1),
            theme_line_color="Custom",
            line_color=(0.761, 0.788, 0.722, 1),
            orientation="vertical",
            padding=dp(12),
            spacing=dp(4),
            size_hint_y=None,
            height=dp(148),
        )
        summary_title = MDLabel(
            text="",
            bold=True,
            font_size="14sp",
            size_hint_y=None,
            height=dp(24),
        )
        summary_detail = MDLabel(
            text="",
            theme_text_color="Secondary",
            font_size="12sp",
            size_hint_y=None,
            height=dp(38),
        )
        preview_label = MDLabel(
            text="",
            font_size="12sp",
            max_lines=3,
            shorten=True,
            size_hint_y=None,
            height=dp(48),
        )
        summary_card.add_widget(summary_title)
        summary_card.add_widget(summary_detail)
        summary_card.add_widget(preview_label)

        scroll_inner = MDBoxLayout(
            orientation="vertical",
            spacing=dp(10),
            size_hint_y=None,
        )
        scroll_inner.bind(minimum_height=scroll_inner.setter("height"))
        scroll_inner.add_widget(scope_label)
        scroll_inner.add_widget(scope_row)
        scroll_inner.add_widget(mode_label)
        scroll_inner.add_widget(mode_row)
        scroll_inner.add_widget(receipt_options_box)
        scroll_inner.add_widget(custom_box)
        scroll_inner.add_widget(summary_card)

        scroll = MDScrollView(do_scroll_x=False, size_hint=(1, 1))
        scroll.add_widget(scroll_inner)
        container.add_widget(scroll)

        cancel_button = MDButton(
            MDButtonText(text="Cancel"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(100),
        )
        send_button_text = MDButtonText(text="Send Batch (0)")
        send_button = MDButton(
            send_button_text,
            style="filled",
            theme_bg_color="Custom",
            md_bg_color=COLORS["navy"],
            theme_width="Custom",
            size_hint_x=None,
            width=dp(165),
            disabled=True,
        )

        dialog = MDDialog(
            MDDialogHeadlineText(text="Batch SMS"),
            MDDialogSupportingText(
                text=(
                    "Only clients with recorded SMS consent and supported Zimbabwe "
                    "numbers (+263 71/72/77/78/79) will be sent."
                )
            ),
            MDDialogContentContainer(container, orientation="vertical"),
            MDDialogButtonContainer(
                Widget(),
                cancel_button,
                send_button,
                spacing=dp(8),
            ),
        )

        def fetch_scope_payments():
            if state["scope"] == "selected":
                return self.store.list_batch_payments(
                    payment_ids=self.selected_payment_ids
                )
            if state["scope"] == "pending":
                return self.store.list_batch_payments(
                    search=self.search_text,
                    status_filter="pending",
                )
            if state["scope"] == "unsent":
                return self.store.list_batch_payments(
                    search=self.search_text,
                    status_filter="unsent",
                )
            return self.store.list_batch_payments(
                search=self.search_text,
                status_filter=self.status_filter,
            )

        def refresh_batch_ui(*_):
            for key, btn in scope_buttons.items():
                active = state["scope"] == key
                btn.md_bg_color = (
                    (0.808, 0.906, 0.737, 1) if active else (0.929, 0.937, 0.898, 1)
                )
            for key, btn in mode_buttons.items():
                active = state["mode"] == key
                btn.md_bg_color = (
                    (0.808, 0.906, 0.737, 1) if active else (0.929, 0.937, 0.898, 1)
                )

            is_custom = state["mode"] == "custom"
            receipt_options_box.height = 0 if is_custom else dp(40)
            receipt_options_box.opacity = 0 if is_custom else 1
            receipt_options_box.disabled = is_custom
            custom_box.height = dp(214) if is_custom else 0
            custom_box.opacity = 1 if is_custom else 0
            custom_box.disabled = not is_custom

            payments = fetch_scope_payments()
            active_template = (
                custom_message_field.text if is_custom else self.template
            )
            plan = prepare_batch_plan(
                payments,
                mode=state["mode"],
                template=active_template,
                include_sent=state["include_sent"],
                deduplicate_phone=state["deduplicate"],
            )
            state["plan"] = plan
            eligible_count = len(plan.eligible)
            summary_title.text = (
                f"Ready to send: {eligible_count} of {len(payments)} record(s)"
            )
            skip_parts = []
            if plan.skipped_no_consent:
                skip_parts.append(f"No consent: {plan.skipped_no_consent}")
            if plan.skipped_already_sent:
                skip_parts.append(f"Already sent: {plan.skipped_already_sent}")
            if plan.skipped_sending:
                skip_parts.append(f"Sending: {plan.skipped_sending}")
            if plan.skipped_invalid_phone:
                skip_parts.append(f"Non-ZW/invalid phone: {plan.skipped_invalid_phone}")
            if plan.skipped_duplicate_phone:
                skip_parts.append(f"Duplicate phone: {plan.skipped_duplicate_phone}")
            if plan.skipped_template_error:
                skip_parts.append(f"Message/template error: {plan.skipped_template_error}")
            summary_detail.text = (
                "Skipped — " + " | ".join(skip_parts)
                if skip_parts
                else "All targeted records are eligible."
            )
            if plan.eligible:
                first = plan.eligible[0]
                preview_label.text = (
                    f"Preview ({first.payment['full_name']}): {first.message}"
                )
            elif plan.errors:
                preview_label.text = plan.errors[0]
            else:
                preview_label.text = "No eligible messages to preview."
            send_button_text.text = f"Send Batch ({eligible_count})"
            send_button.disabled = eligible_count == 0

        for key, btn in scope_buttons.items():
            btn.bind(
                on_release=lambda *_, k=key: (
                    state.__setitem__("scope", k),
                    refresh_batch_ui(),
                )
            )
        for key, btn in mode_buttons.items():
            btn.bind(
                on_release=lambda *_, k=key: (
                    state.__setitem__("mode", k),
                    refresh_batch_ui(),
                )
            )
        include_sent_cb.bind(
            active=lambda _cb, val: (
                state.__setitem__("include_sent", bool(val)),
                refresh_batch_ui(),
            )
        )
        dedup_cb.bind(
            active=lambda _cb, val: (
                state.__setitem__("deduplicate", bool(val)),
                refresh_batch_ui(),
            )
        )
        custom_message_field.bind(text=lambda *_: refresh_batch_ui())
        cancel_button.bind(on_release=lambda *_: dialog.dismiss())

        def on_send_clicked(*_):
            plan = state["plan"]
            if not plan or not plan.eligible:
                return
            if not self.config:
                self._load_sms_config()
            if not self.config:
                self._show_message("SMSPoP not configured", self.config_error)
                return
            campaign_name = campaign_name_field.text.strip() or "Flexi Pay batch notice"
            if state["mode"] == "custom" and len(campaign_name) > 200:
                self._show_message(
                    "Invalid campaign name",
                    "Campaign name must be 200 characters or fewer.",
                )
                return
            template_used = (
                custom_message_field.text
                if state["mode"] == "custom"
                else self.template
            )
            dialog.dismiss()
            count = len(plan.eligible)
            question = (
                f"Send {count} SMS message(s) via SMSPoP?\n\n"
                "This sends real SMS messages and may use SMSPoP account credits."
            )
            if state["mode"] == "receipt" and state["include_sent"]:
                question += "\nAlready-sent receipts in this batch will be resent."
            self._confirm(
                "Confirm Batch SMS",
                question,
                lambda: self._start_batch_send(
                    plan=plan,
                    mode=state["mode"],
                    campaign_name=campaign_name,
                    template_used=template_used,
                    include_sent=state["include_sent"],
                ),
                accept_text=f"Send {count}",
            )

        send_button.bind(on_release=on_send_clicked)
        refresh_batch_ui()
        dialog.open()

    def _start_batch_send(
        self,
        *,
        plan,
        mode,
        campaign_name,
        template_used,
        include_sent,
        named_batch_id=None,
    ):
        total = len(plan.eligible)
        cancel_event = threading.Event()
        self._batch_running = True

        progress_label = MDLabel(
            text=f"Starting batch send for {total} recipient(s)...",
            size_hint_y=None,
            height=dp(56),
        )
        stop_button = MDButton(
            MDButtonText(text="Stop remaining"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(150),
        )
        progress_dialog = MDDialog(
            MDDialogHeadlineText(text="Sending Batch SMS"),
            MDDialogContentContainer(progress_label, orientation="vertical"),
            MDDialogButtonContainer(Widget(), stop_button),
            auto_dismiss=False,
        )
        self._batch_progress_dialog = progress_dialog

        def request_stop(*_):
            cancel_event.set()
            stop_button.disabled = True
            progress_label.text = "Stopping after current SMS..."

        stop_button.bind(on_release=request_stop)
        progress_dialog.open()

        def run_batch():
            sent_count = 0
            failed_count = 0
            runtime_skipped = 0
            error_notes = list(plan.errors)
            sent_payment_ids = []
            aborted_auth = False

            for idx, item in enumerate(plan.eligible, start=1):
                if cancel_event.is_set():
                    runtime_skipped += total - idx + 1
                    break

                payment = item.payment
                payment_id = payment["id"]
                is_resend = (
                    mode == "receipt"
                    and include_sent
                    and payment.get("sms_status") == "sent"
                )
                Clock.schedule_once(
                    lambda *_, i=idx, s=sent_count, f=failed_count, name=payment["full_name"]: (
                        setattr(
                            progress_label,
                            "text",
                            f"Sending {i} of {total}: {name}\nSent: {s} | Failed: {f}",
                        )
                    ),
                    0,
                )

                if mode == "receipt":
                    if not self.store.claim_sms(payment_id, resend=is_resend):
                        runtime_skipped += 1
                        continue
                    self._sending_ids.add(payment_id)
                elif named_batch_id is not None:
                    try:
                        claimed = self.store.claim_named_sms_batch_item(
                            named_batch_id,
                            payment["named_batch_item_id"],
                        )
                    except sqlite3.Error as error:
                        failed_count += 1
                        error_notes.append(
                            f"{payment['full_name']}: could not claim saved recipient: "
                            f"{error}"
                        )
                        continue
                    if not claimed:
                        runtime_skipped += 1
                        continue

                item_campaign = (
                    f"Flexi Pay receipt {payment_id}"
                    if mode == "receipt"
                    else f"{campaign_name} ({idx}/{total})"[:255]
                )
                try:
                    result = send_message(
                        self.config,
                        item.phone_digits,
                        item.message,
                        item_campaign,
                    )
                except SmsPopAuthError as error:
                    if mode == "receipt":
                        self.store.fail_sms(payment_id, error, resend=is_resend)
                    if named_batch_id is not None:
                        try:
                            self.store.update_named_sms_batch_item(
                                named_batch_id,
                                payment["named_batch_item_id"],
                                status="failed",
                                error=str(error),
                            )
                        except sqlite3.Error as save_error:
                            error_notes.append(
                                f"{payment['full_name']}: could not save batch "
                                f"result: {save_error}"
                            )
                    failed_count += 1
                    error_notes.append(f"Stopped on auth error: {error}")
                    aborted_auth = True
                    runtime_skipped += total - idx
                    break
                except SmsPopError as error:
                    if mode == "receipt":
                        self.store.fail_sms(payment_id, error, resend=is_resend)
                    if named_batch_id is not None:
                        try:
                            self.store.update_named_sms_batch_item(
                                named_batch_id,
                                payment["named_batch_item_id"],
                                status="failed",
                                error=str(error),
                            )
                        except sqlite3.Error as save_error:
                            error_notes.append(
                                f"{payment['full_name']}: could not save batch "
                                f"result: {save_error}"
                            )
                    failed_count += 1
                    if len(error_notes) < 8:
                        error_notes.append(f"{payment['full_name']}: {error}")
                else:
                    if mode == "receipt":
                        self.store.complete_sms(
                            payment_id,
                            result.message,
                            result.message_id,
                        )
                    if named_batch_id is not None:
                        try:
                            self.store.update_named_sms_batch_item(
                                named_batch_id,
                                payment["named_batch_item_id"],
                                status="sent",
                                provider_message_id=result.message_id,
                            )
                        except sqlite3.Error as save_error:
                            error_notes.append(
                                f"{payment['full_name']}: SMS accepted, but its "
                                f"result could not be saved: {save_error}"
                            )
                    sent_count += 1
                    if named_batch_id is None:
                        sent_payment_ids.append(payment_id)
                finally:
                    if mode == "receipt":
                        self._sending_ids.discard(payment_id)

            total_skipped = plan.total_skipped + runtime_skipped
            notes = "\n".join(error_notes[:8])
            if cancel_event.is_set() and not aborted_auth:
                notes = ("Cancelled by operator.\n" + notes).strip()
            self.store.record_batch_campaign(
                campaign_name=(
                    "Payment receipts batch" if mode == "receipt" else campaign_name
                ),
                mode=mode,
                message_template=template_used,
                eligible_count=total,
                sent_count=sent_count,
                failed_count=failed_count,
                skipped_count=total_skipped,
                notes=notes,
            )
            Clock.schedule_once(
                lambda *_: self._batch_finished(
                    sent_payment_ids=sent_payment_ids,
                    sent_count=sent_count,
                    failed_count=failed_count,
                    skipped_count=total_skipped,
                    cancelled=cancel_event.is_set(),
                    aborted_auth=aborted_auth,
                    error_notes=error_notes,
                ),
                0,
            )

        threading.Thread(target=run_batch, daemon=True).start()

    def _batch_finished(
        self,
        *,
        sent_payment_ids,
        sent_count,
        failed_count,
        skipped_count,
        cancelled,
        aborted_auth,
        error_notes,
    ):
        self._batch_running = False
        if self._batch_progress_dialog is not None:
            self._batch_progress_dialog.dismiss()
            self._batch_progress_dialog = None
        for pid in sent_payment_ids:
            self.selected_payment_ids.discard(pid)
        self.refresh_payments()

        status_line = (
            "Batch stopped on authentication error."
            if aborted_auth
            else ("Batch stopped early." if cancelled else "Batch SMS complete.")
        )
        lines = [
            status_line,
            f"Sent: {sent_count} | Failed: {failed_count} | Skipped: {skipped_count}",
            "Provider acceptance does not confirm handset delivery.",
        ]
        if error_notes:
            lines.append("")
            lines.append("Details:")
            lines.extend(f"- {note}" for note in error_notes[:6])
        self._show_message("Batch SMS summary", "\n".join(lines))

    def show_batch_history(self):
        logs = self.store.list_batch_campaigns(limit=20)
        if not logs:
            self._show_message(
                "Batch SMS log",
                "No batch SMS campaigns have been run from this account yet.",
            )
            return
        lines = []
        for entry in logs:
            header = (
                f"[{entry['created_at']}] {entry['campaign_name']} ({entry['mode']})"
            )
            counts = (
                f"Sent: {entry['sent_count']}, Failed: {entry['failed_count']}, "
                f"Skipped: {entry['skipped_count']}"
            )
            lines.append(f"{header}\n{counts}")
            if entry["notes"]:
                lines.append(entry["notes"])
            lines.append("")
        content = MDLabel(
            text="\n".join(lines).strip(),
            font_size="13sp",
            size_hint_y=None,
        )
        content.bind(texture_size=lambda inst, size: setattr(inst, "height", size[1]))
        scroll = MDScrollView(
            do_scroll_x=False,
            size_hint=(1, None),
            height=dp(360),
        )
        scroll.add_widget(content)
        close_button = MDButton(
            MDButtonText(text="Close"),
            style="filled",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(110),
        )
        dialog = MDDialog(
            MDDialogHeadlineText(text="Batch SMS history"),
            MDDialogContentContainer(scroll, orientation="vertical"),
            MDDialogButtonContainer(Widget(), close_button),
        )
        close_button.bind(on_release=lambda *_: dialog.dismiss())
        dialog.open()

    def _confirm(self, title, question, on_accept, accept_text):
        dialog = None
        cancel_button = MDButton(
            MDButtonText(text="Cancel"),
            style="text",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(110),
        )
        accept_button = MDButton(
            MDButtonText(text=accept_text),
            style="filled",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(110),
        )

        def cancel(*_):
            dialog.dismiss()

        def accept(*_):
            dialog.dismiss()
            on_accept()

        cancel_button.bind(on_release=cancel)
        accept_button.bind(on_release=accept)
        dialog = MDDialog(
            MDDialogHeadlineText(text=title),
            MDDialogSupportingText(text=question),
            MDDialogButtonContainer(
                Widget(),
                cancel_button,
                accept_button,
                spacing=dp(8),
            ),
        )
        dialog.open()

    def _show_message(self, title, message):
        dialog = None
        close_button = MDButton(
            MDButtonText(text="Close"),
            style="filled",
            theme_width="Custom",
            size_hint_x=None,
            width=dp(110),
        )
        close_button.bind(on_release=lambda *_: dialog.dismiss())
        dialog = MDDialog(
            MDDialogHeadlineText(text=title),
            MDDialogSupportingText(text=message),
            MDDialogButtonContainer(
                Widget(),
                close_button,
            ),
        )
        dialog.open()


if __name__ == "__main__":
    FlexiPayApp().run()
