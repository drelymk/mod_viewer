"""Startup check for a newer GitHub release.

The UI asks once at startup. This only asks GitHub for the latest published
(non-draft, non-prerelease) release of this repository and reports it when it is
newer than the running version and not skipped. Every failure (offline, rate
limit, malformed reply) is silent: the check must never get in the way of using
the app.

The dialog has three outcomes: open the release page, skip that version (kept in
the app config and never offered again; a newer one still is), or decide later
(asked again at the next start).
"""

import json
import re
import urllib.request
import webbrowser

from app.runtime.server import REPO_URL
from app.settings import config
from app.settings.paths import APP_VERSION

LATEST_RELEASE_API = REPO_URL.replace("https://github.com/", "https://api.github.com/repos/") + "/releases/latest"
RELEASES_URL = REPO_URL + "/releases"
_TIMEOUT_SECONDS = 5
_MAX_RESPONSE_BYTES = 1 << 20
SKIPPED_KEY = "skippedUpdateVersion"


def parse_version(text):
    """Numeric tuple for a ``v1.2.3`` style tag, or None when it is not one."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"[vV]?(\d+(?:\.\d+)*)", text.strip())
    return tuple(map(int, match.group(1).split("."))) if match else None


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
    if not (isinstance(url, str) and url.startswith(RELEASES_URL + "/")):
        url = RELEASES_URL
    return tag, url


def find_update(current=APP_VERSION):
    """Return ``(tag, page_url)`` when a newer release exists, else None."""
    current_version = parse_version(current)
    latest = fetch_latest_release()
    if current_version is None or latest is None:
        return None
    if _is_newer(parse_version(latest[0]), current_version):
        return latest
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


class UpdateCheck:
    """Finds a newer release and remembers what was offered.

    The UI shows the dialog (in the selected language) but never supplies a URL
    or version: opening and skipping act only on the release found here.
    """

    def __init__(self):
        self._offered = None

    def check(self):
        """Return ``{"tag", "current"}`` for an unskipped newer release."""
        self._offered = None
        try:
            update = find_update()
            if update is None:
                return None
            skipped = parse_version(load_skipped_version())
            if skipped is not None and not _is_newer(parse_version(update[0]), skipped):
                return None
        except Exception:
            return None
        self._offered = update
        return {"tag": update[0], "current": APP_VERSION}

    def open_page(self):
        if self._offered is None:
            return False
        webbrowser.open(self._offered[1])
        return True

    def skip(self):
        """Skip the offered release; later releases still prompt."""
        if self._offered is None:
            return False
        save_skipped_version(self._offered[0])
        return True
