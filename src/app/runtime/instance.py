"""Hand mod launches from later viewer processes to the running viewer (Windows).

The first viewer to take the per-user mutex becomes the host and serves a
current-user-only named pipe. A viewer started with ``--reuse-window`` sends one
bounded JSON request to that pipe and exits only after the host acknowledges it.
Every failure path returns control to the caller, which then starts a normal
window, so a launch is never lost. A path received here is only a candidate:
the host authorizes it through the bridge, never through this module.
"""

import ctypes
from ctypes import wintypes
import json
import logging
import os
import threading
import time

_LOGGER = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 8192
_MAX_PATH_CHARS = 32767
_ACK_BYTES = 256
_READ_TIMEOUT_MS = 2000
_WRITE_TIMEOUT_MS = 2000
_CLOSE_WAIT_MS = 1000
_CONNECT_RETRY_SECONDS = 0.05
DEFAULT_FORWARD_TIMEOUT = 4.0

_ACCESS_SYNCHRONIZE = 0x00100000
_GENERIC_READ_WRITE = 0xC0000000
_FILE_FLAG_OVERLAPPED = 0x40000000
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
_SECURITY_IDENTIFICATION_ONLY = 0x00110000
_PIPE_ACCESS_DUPLEX = 0x3
_PIPE_READMODE_MESSAGE = 0x2
_PIPE_MESSAGE_MODE = 0x4 | _PIPE_READMODE_MESSAGE
_PIPE_REJECT_REMOTE_CLIENTS = 0x8
_OPEN_EXISTING = 3
_INVALID_HANDLE = wintypes.HANDLE(-1).value
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_DACL_SECURITY_INFORMATION = 0x4

_ERROR_FILE_NOT_FOUND = 2
_ERROR_PIPE_BUSY = 231
_ERROR_MORE_DATA = 234
_ERROR_IO_PENDING = 997
_ERROR_PIPE_CONNECTED = 535
_ERROR_ALREADY_EXISTS = 183


class _Overlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _Stopped(Exception):
    pass


class _Oversize(Exception):
    pass


class Names:
    """The kernel object names that identify one viewer host."""

    def __init__(self, mutex, pipe):
        self.mutex = mutex
        self.pipe = pipe


_native = None


def _load():
    global _native
    if _native is not None:
        return _native
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    handle, dword, void_p = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
    pointer = ctypes.POINTER
    overlapped = pointer(_Overlapped)
    signatures = {
        (kernel, "CreateMutexW"): ((void_p, wintypes.BOOL, wintypes.LPCWSTR), handle),
        (kernel, "OpenMutexW"): ((dword, wintypes.BOOL, wintypes.LPCWSTR), handle),
        (kernel, "CloseHandle"): ((handle,), wintypes.BOOL),
        (kernel, "CreateEventW"): (
            (void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR),
            handle,
        ),
        (kernel, "SetEvent"): ((handle,), wintypes.BOOL),
        (kernel, "WaitForMultipleObjects"): (
            (dword, pointer(handle), wintypes.BOOL, dword),
            dword,
        ),
        (kernel, "GetOverlappedResult"): (
            (handle, overlapped, pointer(dword), wintypes.BOOL),
            wintypes.BOOL,
        ),
        (kernel, "CancelIoEx"): ((handle, overlapped), wintypes.BOOL),
        (kernel, "CreateNamedPipeW"): (
            (
                wintypes.LPCWSTR,
                dword,
                dword,
                dword,
                dword,
                dword,
                dword,
                pointer(_SecurityAttributes),
            ),
            handle,
        ),
        (kernel, "ConnectNamedPipe"): ((handle, overlapped), wintypes.BOOL),
        (kernel, "DisconnectNamedPipe"): ((handle,), wintypes.BOOL),
        (kernel, "CreateFileW"): (
            (wintypes.LPCWSTR, dword, dword, void_p, dword, dword, handle),
            handle,
        ),
        (kernel, "SetNamedPipeHandleState"): (
            (handle, pointer(dword), void_p, void_p),
            wintypes.BOOL,
        ),
        (kernel, "ReadFile"): (
            (handle, void_p, dword, pointer(dword), overlapped),
            wintypes.BOOL,
        ),
        (kernel, "WriteFile"): (
            (handle, void_p, dword, pointer(dword), overlapped),
            wintypes.BOOL,
        ),
        (kernel, "GetNamedPipeServerProcessId"): (
            (handle, pointer(dword)),
            wintypes.BOOL,
        ),
        (kernel, "GetCurrentProcess"): ((), handle),
        (kernel, "LocalFree"): ((void_p,), void_p),
        (advapi, "OpenProcessToken"): ((handle, dword, pointer(handle)), wintypes.BOOL),
        (advapi, "GetTokenInformation"): (
            (handle, ctypes.c_int, void_p, dword, pointer(dword)),
            wintypes.BOOL,
        ),
        (advapi, "ConvertSidToStringSidW"): (
            (void_p, pointer(wintypes.LPWSTR)),
            wintypes.BOOL,
        ),
        (advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW"): (
            (wintypes.LPCWSTR, dword, pointer(void_p), void_p),
            wintypes.BOOL,
        ),
        (advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW"): (
            (void_p, dword, dword, pointer(wintypes.LPWSTR), void_p),
            wintypes.BOOL,
        ),
        (advapi, "GetKernelObjectSecurity"): (
            (handle, dword, void_p, dword, pointer(dword)),
            wintypes.BOOL,
        ),
        (user, "AllowSetForegroundWindow"): ((dword,), wintypes.BOOL),
        (user, "SetForegroundWindow"): ((handle,), wintypes.BOOL),
        (user, "IsIconic"): ((handle,), wintypes.BOOL),
        (user, "ShowWindow"): ((handle, ctypes.c_int), wintypes.BOOL),
    }
    for (library, name), (argtypes, restype) in signatures.items():
        function = getattr(library, name)
        function.argtypes = argtypes
        function.restype = restype
    _native = (kernel, advapi, user)
    return _native


def _last_error():
    return ctypes.get_last_error()


def _current_user_sid():
    kernel, advapi, _ = _load()
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(
        kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
    ):
        raise ctypes.WinError(_last_error())
    try:
        size = wintypes.DWORD()
        advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi.GetTokenInformation(
            token, _TOKEN_USER, buffer, size, ctypes.byref(size)
        ):
            raise ctypes.WinError(_last_error())
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)


def default_names():
    sid = _current_user_sid()
    return Names("Local\\ModViewer.Instance", "\\\\.\\pipe\\ModViewer.Instance." + sid)


def pipe_sddl():
    """Allow only the current user; the DACL is protected from inheritance."""
    return "D:P(A;;GA;;;%s)" % _current_user_sid()


def parse_request(data):
    """Return the validated request dict, or None for anything but the exact shape."""
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_REQUEST_BYTES:
        return None
    try:
        request = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(request, dict) or set(request) != {"path", "disabled_ini"}:
        return None
    path, disabled_ini = request["path"], request["disabled_ini"]
    if type(disabled_ini) is not bool:
        return None
    if path is None:
        return {"path": None, "disabled_ini": disabled_ini}
    if (
        type(path) is not str
        or not path
        or len(path) > _MAX_PATH_CHARS
        or "\0" in path
        or not os.path.isabs(path)
        or not os.path.isdir(path)
    ):
        return None
    return {"path": path, "disabled_ini": disabled_ini}


def _finish_io(handle, overlapped, timeout_ms, stop):
    kernel = _load()[0]
    handles = [overlapped.hEvent] + ([stop] if stop else [])
    waited = kernel.WaitForMultipleObjects(
        len(handles), (wintypes.HANDLE * len(handles))(*handles), False, timeout_ms
    )
    transferred = wintypes.DWORD()
    if waited != _WAIT_OBJECT_0:
        kernel.CancelIoEx(handle, ctypes.byref(overlapped))
        kernel.GetOverlappedResult(
            handle, ctypes.byref(overlapped), ctypes.byref(transferred), True
        )
        raise _Stopped() if stop and waited == _WAIT_OBJECT_0 + 1 else TimeoutError()
    if not kernel.GetOverlappedResult(
        handle, ctypes.byref(overlapped), ctypes.byref(transferred), False
    ):
        error = _last_error()
        if error == _ERROR_MORE_DATA:
            raise _Oversize()
        raise ctypes.WinError(error)
    return transferred.value


def _run_io(handle, start, timeout_ms, stop=None):
    """Run one overlapped operation with a deadline; ``start`` receives the OVERLAPPED."""
    kernel = _load()[0]
    event = kernel.CreateEventW(None, True, False, None)
    if not event:
        raise ctypes.WinError(_last_error())
    overlapped = _Overlapped()
    overlapped.hEvent = event
    try:
        if start(ctypes.byref(overlapped)):
            return _finish_io(handle, overlapped, timeout_ms, stop)
        error = _last_error()
        if error == _ERROR_IO_PENDING:
            return _finish_io(handle, overlapped, timeout_ms, stop)
        if error == _ERROR_PIPE_CONNECTED:
            return 0
        if error == _ERROR_MORE_DATA:
            raise _Oversize()
        raise ctypes.WinError(error)
    finally:
        kernel.CloseHandle(event)


def _read_message(handle, limit, timeout_ms, stop=None):
    kernel = _load()[0]
    buffer = ctypes.create_string_buffer(limit)

    def start(overlapped):
        return kernel.ReadFile(handle, buffer, limit, None, overlapped)

    count = _run_io(handle, start, timeout_ms, stop)
    return buffer.raw[:count]


def _write_message(handle, data, timeout_ms):
    kernel = _load()[0]
    buffer = ctypes.create_string_buffer(data, len(data))

    def start(overlapped):
        return kernel.WriteFile(handle, buffer, len(data), None, overlapped)

    _run_io(handle, start, timeout_ms)


def _create_pipe(name):
    """Create the single, current-user-only, local-only server pipe instance."""
    kernel, advapi, _ = _load()
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        pipe_sddl(), _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(_last_error())
    try:
        attributes = _SecurityAttributes(
            ctypes.sizeof(_SecurityAttributes), descriptor, False
        )
        handle = kernel.CreateNamedPipeW(
            name,
            _PIPE_ACCESS_DUPLEX
            | _FILE_FLAG_OVERLAPPED
            | _FILE_FLAG_FIRST_PIPE_INSTANCE,
            _PIPE_MESSAGE_MODE | _PIPE_REJECT_REMOTE_CLIENTS,
            1,
            MAX_REQUEST_BYTES,
            MAX_REQUEST_BYTES,
            0,
            ctypes.byref(attributes),
        )
    finally:
        kernel.LocalFree(descriptor)
    if handle == _INVALID_HANDLE or handle is None:
        raise ctypes.WinError(_last_error())
    return handle


def pipe_dacl(handle):
    """Return the SDDL DACL of a pipe handle (used to verify the access policy)."""
    kernel, advapi, _ = _load()
    size = wintypes.DWORD()
    advapi.GetKernelObjectSecurity(
        handle, _DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(size)
    )
    buffer = ctypes.create_string_buffer(size.value)
    if not advapi.GetKernelObjectSecurity(
        handle, _DACL_SECURITY_INFORMATION, buffer, size, ctypes.byref(size)
    ):
        raise ctypes.WinError(_last_error())
    text = wintypes.LPWSTR()
    if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        buffer,
        _SDDL_REVISION_1,
        _DACL_SECURITY_INFORMATION,
        ctypes.byref(text),
        None,
    ):
        raise ctypes.WinError(_last_error())
    try:
        return text.value
    finally:
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))


class Host:
    """Owns the host mutex and serves launch requests one connection at a time."""

    def __init__(self, handler, mutex, pipe, stop):
        self._handler = handler
        self._mutex = mutex
        self._pipe = pipe
        self._stop = stop
        self._thread = threading.Thread(
            target=self._serve, name="viewer-instance-host", daemon=True
        )

    @classmethod
    def start(cls, handler, names=None):
        """Become the host, or return None when another viewer already is.

        ``handler(request)`` returns None to reject a request, or a callable that
        applies it after the acknowledgement has been sent.
        """
        if os.name != "nt":
            return None
        kernel = _load()[0]
        try:
            names = names or default_names()
            mutex = kernel.CreateMutexW(None, False, names.mutex)
            if not mutex:
                return None
            if _last_error() == _ERROR_ALREADY_EXISTS:
                kernel.CloseHandle(mutex)
                return None
        except OSError:
            _LOGGER.debug("Viewer host mutex unavailable", exc_info=True)
            return None
        try:
            pipe = _create_pipe(names.pipe)
        except OSError:
            _LOGGER.debug("Viewer host pipe unavailable", exc_info=True)
            kernel.CloseHandle(mutex)
            return None
        stop = kernel.CreateEventW(None, True, False, None)
        host = cls(handler, mutex, pipe, stop)
        host._thread.start()
        return host

    def close(self):
        kernel = _load()[0]
        kernel.SetEvent(self._stop)
        self._thread.join(5)
        if not self._thread.is_alive():
            kernel.CloseHandle(self._stop)
        kernel.CloseHandle(self._mutex)

    def _serve(self):
        kernel = _load()[0]
        try:
            while True:
                try:
                    _run_io(
                        self._pipe,
                        lambda overlapped: kernel.ConnectNamedPipe(self._pipe, overlapped),
                        _INFINITE,
                        self._stop,
                    )
                except _Stopped:
                    return
                except OSError:
                    _LOGGER.debug("Viewer host listen failed", exc_info=True)
                    return
                try:
                    self._serve_connection()
                except Exception:
                    _LOGGER.debug("Viewer host request failed", exc_info=True)
                finally:
                    kernel.DisconnectNamedPipe(self._pipe)
        finally:
            kernel.CloseHandle(self._pipe)

    def _serve_connection(self):
        try:
            data = _read_message(self._pipe, MAX_REQUEST_BYTES, _READ_TIMEOUT_MS)
        except (_Oversize, TimeoutError):
            data = None
        request = parse_request(data) if data is not None else None
        apply_request = None
        if request is not None:
            try:
                apply_request = self._handler(request)
            except Exception:
                _LOGGER.debug("Viewer host handler failed", exc_info=True)
        ack = json.dumps({"ok": apply_request is not None}).encode("ascii")
        try:
            _write_message(self._pipe, ack, _WRITE_TIMEOUT_MS)
            # Wait for the client to hang up so disconnecting cannot discard the ack.
            _read_message(self._pipe, 1, _CLOSE_WAIT_MS, self._stop)
        except (OSError, TimeoutError, _Oversize, _Stopped):
            pass
        if apply_request is not None:
            try:
                apply_request()
            except Exception:
                _LOGGER.debug("Viewer launch delivery failed", exc_info=True)


def _host_exists(names):
    kernel = _load()[0]
    mutex = kernel.OpenMutexW(_ACCESS_SYNCHRONIZE, False, names.mutex)
    if not mutex:
        return False
    kernel.CloseHandle(mutex)
    return True


def _exchange(names, payload, deadline):
    kernel, _, user = _load()
    while True:
        handle = kernel.CreateFileW(
            names.pipe,
            _GENERIC_READ_WRITE,
            0,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_OVERLAPPED | _SECURITY_IDENTIFICATION_ONLY,
            None,
        )
        if handle != _INVALID_HANDLE and handle is not None:
            break
        if _last_error() not in (_ERROR_FILE_NOT_FOUND, _ERROR_PIPE_BUSY):
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(_CONNECT_RETRY_SECONDS)
    try:
        mode = wintypes.DWORD(_PIPE_READMODE_MESSAGE)
        if not kernel.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None):
            return False
        server = wintypes.DWORD()
        if kernel.GetNamedPipeServerProcessId(handle, ctypes.byref(server)):
            user.AllowSetForegroundWindow(server.value)
        remaining = max(int((deadline - time.monotonic()) * 1000), 1)
        _write_message(handle, payload, remaining)
        remaining = max(int((deadline - time.monotonic()) * 1000), 1)
        reply = _read_message(handle, _ACK_BYTES, remaining)
        ack = json.loads(reply.decode("utf-8"))
        return isinstance(ack, dict) and ack.get("ok") is True
    except (OSError, TimeoutError, _Oversize, UnicodeDecodeError, ValueError):
        return False
    finally:
        kernel.CloseHandle(handle)


def forward_launch(path, disabled_ini, names=None, timeout=DEFAULT_FORWARD_TIMEOUT):
    """Ask the running host to open ``path`` (or just focus); True once it acknowledged.

    Returns False immediately when no host exists and after ``timeout`` seconds
    when one exists but does not answer, so the caller can start its own window.
    """
    if os.name != "nt":
        return False
    try:
        names = names or default_names()
        if not _host_exists(names):
            return False
        payload = json.dumps(
            {"path": path, "disabled_ini": bool(disabled_ini)}, separators=(",", ":")
        ).encode("utf-8")
        if len(payload) > MAX_REQUEST_BYTES:
            return False
        return _exchange(names, payload, time.monotonic() + timeout)
    except OSError:
        _LOGGER.debug("Viewer hand-off failed", exc_info=True)
        return False


def focus_window(window):
    """Best-effort restore and raise of the native window; never raises."""
    if window is None:
        return
    try:
        window.show()
    except Exception:
        _LOGGER.debug("Window show failed", exc_info=True)
    try:
        user = _load()[2]
        hwnd = wintypes.HANDLE(window.native.Handle.ToInt64())
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)
        user.SetForegroundWindow(hwnd)
    except Exception:
        _LOGGER.debug("Window raise failed", exc_info=True)
