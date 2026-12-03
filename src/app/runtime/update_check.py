"""Startup check for a newer GitHub release.

Runs once in the background after the window opens. It only asks GitHub for the
latest published (non-draft, non-prerelease) release of this repository and, if
that is newer than the running version, offers to open its release page. Every
failure (offline, rate limit, malformed reply) is silent: the check must never
get in the way of using the app.

The dialog has three outcomes: open the release page, skip that version (it is
remembered in the app config and never offered again; a newer one still is), or
decide later (asked again at the next start).
"""

import json
import re
import sys
import urllib.request
import webbrowser

from app.settings import config
from app.settings.paths import APP_VERSION

REPOSITORY = "drelymk/mod_viewer"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
_RELEASE_PAGE_PREFIX = RELEASES_URL + "/"
_TIMEOUT_SECONDS = 5
_MAX_RESPONSE_BYTES = 1 << 20
_VERSION_PART = re.compile(r"\d+")
SKIPPED_KEY = "skippedUpdateVersion"

OPEN, SKIP, LATER = "open", "skip", "later"


def parse_version(text):
    """Numeric tuple for a ``v1.2.3`` style tag, or None when it is not one."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"[vV]?(\d+(?:\.\d+)*)", text.strip())
    if not match:
        return None
    return tuple(int(part) for part in _VERSION_PART.findall(match.group(1)))


def _is_newer(candidate, current):
    # Pad so 4.0 and 4.0.0 compare equal.
    width = max(len(candidate), len(current))
    return (candidate + (0,) * (width - len(candidate))
            > current + (0,) * (width - len(current)))


def fetch_latest_release(timeout=_TIMEOUT_SECONDS):
    """Return ``(tag, page_url)`` of the latest release, or None."""
    request = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "mod-viewer-update-check",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(_MAX_RESPONSE_BYTES))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    tag = payload.get("tag_name")
    if payload.get("draft") or payload.get("prerelease") or parse_version(tag) is None:
        return None
    url = payload.get("html_url")
    # Only ever open this project's own release pages, whatever the reply says.
    if not (isinstance(url, str) and url.startswith(_RELEASE_PAGE_PREFIX)):
        url = RELEASES_URL
    return tag, url


def find_update(current=APP_VERSION, fetch=fetch_latest_release):
    """Return ``(tag, page_url)`` when a newer release exists, else None."""
    current_version = parse_version(current)
    latest = fetch()
    if current_version is None or latest is None:
        return None
    tag, url = latest
    if _is_newer(parse_version(tag), current_version):
        return tag, url
    return None


def load_skipped_version():
    """Version the user chose to skip, or None (also when config is unusable)."""
    try:
        value = config.read_config().get(SKIPPED_KEY)
    except ValueError:
        return None
    return value if isinstance(value, str) else None


@config.transaction()
def save_skipped_version(tag):
    """Remember *tag* in the config, leaving every other setting as is."""
    try:
        value = config.read_config()
        value[SKIPPED_KEY] = tag
        config.write_config(value)
    except ValueError:
        pass  # unreadable/unsupported config stays untouched


def ask_user(window, tag):
    """Ask what to do about *tag*; returns OPEN, SKIP or LATER."""
    message = (
        f"A new version of 3DMigoto Mod Viewer is available: {tag} "
        f"(you have v{APP_VERSION}).\n\n"
        "Yes: open the release page\n"
        "No: skip this version\n"
        "Cancel: remind me next time"
    )
    title = "Update available"
    if sys.platform != "win32":
        return OPEN if window.create_confirmation_dialog(title, message) else LATER
    import ctypes

    MB_YESNOCANCEL, MB_ICONINFORMATION = 0x3, 0x40
    MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
    IDYES, IDNO = 6, 7
    answer = ctypes.windll.user32.MessageBoxW(
        None, message, title,
        MB_YESNOCANCEL | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST)
    return {IDYES: OPEN, IDNO: SKIP}.get(answer, LATER)


def check_for_update(window, find=find_update, open_url=webbrowser.open,
                     ask=ask_user, load_skipped=load_skipped_version,
                     save_skipped=save_skipped_version):
    """Offer a newer release. Safe to run on any thread."""
    try:
        update = find()
        if update is None:
            return
        tag, url = update
        skipped = parse_version(load_skipped())
        if skipped is not None and not _is_newer(parse_version(tag), skipped):
            return
        choice = ask(window, tag)
        if choice == OPEN:
            open_url(url)
        elif choice == SKIP:
            save_skipped(tag)
    except Exception:
        pass
