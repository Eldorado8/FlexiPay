from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


GITHUB_REPOSITORY = "Eldorado8/FlexiPay"
LATEST_RELEASE_URL = (
    f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
)
INSTALLER_ASSET_NAME = "FlexiPay-Setup.exe"
MAX_INSTALLER_SIZE = 512 * 1024 * 1024
_VERSION_PATTERN = re.compile(
    r"^v?(?P<version>\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)$"
)
_DIGEST_PATTERN = re.compile(r"^sha256:([a-fA-F0-9]{64})$")


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class ReleaseUpdate:
    tag_name: str
    version: str
    html_url: str
    notes: str
    download_url: str
    sha256: str
    size: int


def _version_key(value):
    match = _VERSION_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise UpdateError(f"Unsupported release version: {value!r}")
    version = match.group("version").split("+", 1)[0].split("-", 1)[0]
    return tuple(int(part) for part in version.split("."))


def _github_release_url(value):
    if not isinstance(value, str):
        raise UpdateError("The release does not provide a valid installer URL.")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or not parsed.path.startswith(
            f"/{GITHUB_REPOSITORY}/releases/download/"
        )
    ):
        raise UpdateError("The release installer URL is not a trusted GitHub URL.")
    return value


def find_latest_update(current_version, *, opener=urlopen):
    request = Request(
        LATEST_RELEASE_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "FlexiPay-Desktop-Updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with opener(request, timeout=20) as response:
            payload = response.read(2 * 1024 * 1024 + 1)
    except HTTPError as error:
        if error.code == 404:
            raise UpdateError("No published GitHub release is available yet.") from error
        raise UpdateError(f"GitHub release check failed (HTTP {error.code}).") from error
    except (OSError, URLError) as error:
        raise UpdateError(f"Could not check GitHub Releases: {error}") from error

    if len(payload) > 2 * 1024 * 1024:
        raise UpdateError("GitHub returned an unexpectedly large release response.")
    try:
        release = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise UpdateError("GitHub returned invalid release metadata.") from error
    if not isinstance(release, dict):
        raise UpdateError("GitHub returned an invalid release record.")

    tag_name = release.get("tag_name")
    release_version = _version_key(tag_name)
    installed_version = _version_key(current_version)
    if release_version <= installed_version:
        return None

    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("The GitHub release has no downloadable installer assets.")
    asset = next(
        (
            candidate
            for candidate in assets
            if isinstance(candidate, dict)
            and candidate.get("name") == INSTALLER_ASSET_NAME
        ),
        None,
    )
    if asset is None:
        raise UpdateError(
            f"Release {tag_name} is missing {INSTALLER_ASSET_NAME}."
        )

    asset_digest = asset.get("digest")
    digest_match = (
        _DIGEST_PATTERN.fullmatch(asset_digest)
        if isinstance(asset_digest, str)
        else None
    )
    if digest_match is None:
        raise UpdateError(
            "The release installer has no valid GitHub SHA-256 digest; "
            "refusing an unverified update."
        )
    size = asset.get("size")
    if type(size) is not int or size <= 0 or size > MAX_INSTALLER_SIZE:
        raise UpdateError("The release installer has an invalid or excessive size.")
    html_url = release.get("html_url")
    if (
        not isinstance(html_url, str)
        or urlsplit(html_url).scheme != "https"
        or urlsplit(html_url).hostname != "github.com"
        or not urlsplit(html_url).path.startswith(
            f"/{GITHUB_REPOSITORY}/releases/tag/"
        )
    ):
        raise UpdateError("The release does not provide a valid GitHub page URL.")
    notes = release.get("body") or ""
    if not isinstance(notes, str):
        raise UpdateError("The release notes have an invalid format.")

    return ReleaseUpdate(
        tag_name=tag_name,
        version=".".join(str(part) for part in release_version),
        html_url=html_url,
        notes=notes,
        download_url=_github_release_url(asset.get("browser_download_url")),
        sha256=digest_match.group(1).lower(),
        size=size,
    )


def download_installer(update, directory, *, opener=urlopen):
    download_directory = Path(directory)
    try:
        download_directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise UpdateError(f"Could not prepare the update download folder: {error}") from error
    installer_path = download_directory / "FlexiPay-Setup.exe"
    partial_path = installer_path.with_suffix(".exe.download")
    digest = hashlib.sha256()
    bytes_written = 0
    complete = False

    request = Request(
        update.download_url,
        headers={"User-Agent": "FlexiPay-Desktop-Updater"},
    )
    try:
        with opener(request, timeout=60) as response, partial_path.open("wb") as file:
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    advertised_size = int(content_length)
                except ValueError as error:
                    raise UpdateError("The installer has an invalid download size.") from error
                if advertised_size != update.size:
                    raise UpdateError("The installer size does not match release metadata.")

            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                bytes_written += len(chunk)
                if bytes_written > MAX_INSTALLER_SIZE or bytes_written > update.size:
                    raise UpdateError("The installer download exceeds its expected size.")
                digest.update(chunk)
                file.write(chunk)

        if bytes_written != update.size:
            raise UpdateError("The installer download is incomplete.")
        if digest.hexdigest() != update.sha256:
            raise UpdateError("The downloaded installer failed its SHA-256 check.")
        partial_path.replace(installer_path)
        complete = True
        return installer_path
    except UpdateError:
        raise
    except (OSError, URLError) as error:
        raise UpdateError(f"Could not download the GitHub release installer: {error}") from error
    finally:
        if not complete:
            partial_path.unlink(missing_ok=True)
