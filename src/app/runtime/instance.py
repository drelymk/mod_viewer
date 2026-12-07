"""Hand mod launches from later viewer processes to the running viewer (Windows).

The first viewer to take the per-user, per-session mutex hosts a named pipe. The
pipe's default DACL lets only its creator, SYSTEM and administrators write, and
clients only connect while the mutex exists, so a pipe squatted by another user
is never trusted. A viewer started with ``--reuse-window`` sends one JSON
request and exits only after the host acknowledges it; every failure starts a
normal window instead. A forwarded path is only a candidate: the host
authorizes it through the bridge, never here.
"""

import ctypes
from ctypes import wintypes
import functools
import json
import logging
import os
import threading
from multiprocessing.connection import Client, Listener

_LOGGER = logging.getLogger(__name__)

NAME = "ModViewer.Instance"
MAX_REQUEST_BYTES = 8192
_READ_TIMEOUT = 2.0
_FORWARD_TIMEOUT = 4.0
_SYNCHRONIZE = 0x00100000
_ERROR_ALREADY_EXISTS = 183
_ASFW_ANY = -1
_SW_RESTORE = 9


@functools.cache
def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel


def _names(name):
    user = os.environ.get("USERNAME", "")
    return "Local\\" + name, "\\\\.\\pipe\\%s.%s" % (name, user)


def parse_request(data):
    """Return ``{path, disabled_ini}`` for exactly that shape, else None."""
    try:
        request = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if (
        not isinstance(request, dict)
        or set(request) != {"path", "disabled_ini"}
        or type(request["disabled_ini"]) is not bool
        or not (request["path"] is None or type(request["path"]) is str)
    ):
        return None
    return request


def serve(handler, name=NAME):
    """Host launch requests on a daemon thread; return a stop callable or None.

    None means another viewer already hosts. ``handler(request)`` returns None
    to reject a request, or a callable that applies it after the ack was sent.
    """
    if os.name != "nt":
        return None
    mutex_name, address = _names(name)
    kernel = _kernel32()
    mutex = kernel.CreateMutexW(None, False, mutex_name)
    if not mutex:
        return None
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel.CloseHandle(mutex)
        return None
    try:
        listener = Listener(address, family="AF_PIPE")
    except OSError:
        _LOGGER.debug("Viewer host pipe unavailable", exc_info=True)
        kernel.CloseHandle(mutex)
        return None
    stopped = threading.Event()

    def run():
        while True:
            try:
                connection = listener.accept()
            except OSError:
                return
            apply = None
            with connection:
                try:
                    if connection.poll(_READ_TIMEOUT):
                        request = parse_request(connection.recv_bytes(MAX_REQUEST_BYTES))
                        if request is not None and not stopped.is_set():
                            apply = handler(request)
                    connection.send_bytes(b"1" if apply else b"0")
                except Exception:
                    _LOGGER.debug("Viewer launch request failed", exc_info=True)
                    apply = None
            if apply:
                try:
                    apply()
                except Exception:
                    _LOGGER.debug("Viewer launch delivery failed", exc_info=True)

    threading.Thread(target=run, name="viewer-instance-host", daemon=True).start()

    def stop():
        stopped.set()
        kernel.CloseHandle(mutex)

    return stop


def forward(path, disabled_ini, name=NAME, timeout=_FORWARD_TIMEOUT):
    """Ask the running host to open ``path`` (None only focuses); True once acked."""
    if os.name != "nt":
        return False
    mutex_name, address = _names(name)
    kernel = _kernel32()
    mutex = kernel.OpenMutexW(_SYNCHRONIZE, False, mutex_name)
    if not mutex:
        return False
    kernel.CloseHandle(mutex)
    payload = json.dumps({"path": path, "disabled_ini": bool(disabled_ini)}).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        return False
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(_ASFW_ANY)
        with Client(address, family="AF_PIPE") as connection:
            connection.send_bytes(payload)
            return bool(connection.poll(timeout)) and connection.recv_bytes(1) == b"1"
    except (OSError, EOFError):
        _LOGGER.debug("Viewer hand-off failed", exc_info=True)
        return False


def focus_window(window):
    """Best-effort restore and raise of the native window; never raises."""
    try:
        hwnd = wintypes.HWND(window.native.Handle.ToInt64())
        user32 = ctypes.windll.user32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        _LOGGER.debug("Window raise failed", exc_info=True)
