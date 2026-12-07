"""Startup and forwarded launch requests for the Mod Viewer window."""

import threading

LAUNCH_EVENT = "mod-viewer-launch-request"


class LaunchRequests:
    """Queue mod launches until the page can take them, then push them as events.

    A request forwarded by another viewer process is only a candidate path: it
    is authorized here through the same launch-selection rule as the startup
    mod and is never trusted on its own. Until the page has consumed its startup
    request, the latest forwarded mod replaces it instead of racing the page.
    """

    def __init__(self, access, emit, focus):
        self._access = access
        self._emit = emit
        self._focus = focus
        self._lock = threading.Lock()
        self._startup = None
        self._consumed = False

    def set_startup(self, path, disabled_ini):
        try:
            folder = self._access.remember_mod_launch_selection(path)
        except (OSError, TypeError, ValueError) as error:
            request = {"error": str(error)}
        else:
            request = {"path": folder, "disabled_ini": bool(disabled_ini)}
        with self._lock:
            self._startup = request

    def consume(self):
        with self._lock:
            request, self._startup = self._startup, None
            self._consumed = True
        return request

    def receive(self, request):
        """Authorize a forwarded request; return a callable that applies it, or None."""
        launch = None
        if request["path"] is not None:
            try:
                folder = self._access.remember_mod_launch_selection(request["path"])
            except (OSError, TypeError, ValueError):
                return None
            launch = {"path": folder, "disabled_ini": request["disabled_ini"]}
        with self._lock:
            push = launch is not None and self._consumed
            if launch is not None and not self._consumed:
                self._startup = launch

        def apply():
            if push:
                self._emit(LAUNCH_EVENT, launch)
            self._focus()

        return apply
