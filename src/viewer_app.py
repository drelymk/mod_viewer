"""
3DMigoto Mod Viewer - Desktop App
---------------------------------
Native window app: pick any 3DMigoto mod folder and preview all meshes in 3D.
Mesh data is built in-memory (no OBJ/MTL/PNG files written to disk).

Install:  pip install -r requirements.txt
Run:      python viewer_app.py

This module is only the entry point. The application lives in the `app`
package and the user interface in `web/`.
"""

import argparse
import multiprocessing
import os
import sys

try:
    import webview
except ImportError:
    print("Missing dependency.  Run:  pip install pywebview")
    raise

from app.bridge.api import ModViewerAPI
from app.runtime import instance, server, webview2

__all__ = ["ModViewerAPI", "main", "parse_args"]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="3DMigoto Mod Viewer")
    parser.add_argument(
        "mod_folder",
        nargs="?",
        help="Mod folder to open on startup",
    )
    parser.add_argument(
        "--disabled-ini",
        action="store_true",
        help="Open the startup mod using DISABLED INIs",
    )
    parser.add_argument(
        "--reuse-window",
        action="store_true",
        help="Open the mod in an already running viewer instead of a new window",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not webview2.is_installed():
        webview2.report_missing()
        return 1

    mod_folder = os.path.abspath(args.mod_folder) if args.mod_folder else None
    if args.reuse_window and instance.forward_launch(mod_folder, args.disabled_ini):
        return 0

    api = ModViewerAPI(
        startup_mod=args.mod_folder,
        startup_disabled_ini=args.disabled_ini,
    )
    host = instance.Host.start(api._receive_launch_request)
    if host is None and args.reuse_window:
        # Another viewer may have become the host while this one was starting.
        if instance.forward_launch(mod_folder, args.disabled_ini):
            return 0
    try:
        window = webview.create_window(
            "3DMigoto Mod Viewer",
            url=server.start(),
            js_api=api,
            width=1400,
            height=900,
            min_size=(900, 600),
        )
        api._window = window
        webview.start()
    finally:
        if host is not None:
            host.close()
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
