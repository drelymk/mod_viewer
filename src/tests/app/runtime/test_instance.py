import json
import os
import threading
import time
import uuid

import pytest

from app.runtime import instance

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows named pipes")


@pytest.fixture
def names():
    token = uuid.uuid4().hex
    return instance.Names(
        "Local\\ModViewer.Test." + token,
        "\\\\.\\pipe\\ModViewer.Test." + token,
    )


@pytest.fixture
def start_host(names):
    hosts = []

    def start(handler):
        host = instance.Host.start(handler, names)
        if host is not None:
            hosts.append(host)
        return host

    yield start
    for host in hosts:
        host.close()


class Recorder:
    def __init__(self, accept=True):
        self.accept = accept
        self.requests = []
        self.applied = threading.Event()

    def __call__(self, request):
        self.requests.append(request)
        return self.applied.set if self.accept else None


def raw_exchange(names, payload, timeout=3.0):
    return instance._exchange(names, payload, time.monotonic() + timeout)


def test_host_lifecycle_forwards_requests_and_falls_back(names, start_host, tmp_path):
    mod = str(tmp_path)

    assert instance.forward_launch(mod, False, names, timeout=0.2) is False

    recorder = Recorder()
    host = start_host(recorder)
    assert host is not None
    assert instance.Host.start(Recorder(), names) is None

    assert instance.forward_launch(mod, True, names) is True
    assert recorder.applied.wait(2)
    assert recorder.requests == [{"path": mod, "disabled_ini": True}]

    recorder.applied.clear()
    assert instance.forward_launch(None, False, names) is True
    assert recorder.applied.wait(2)
    assert recorder.requests[-1] == {"path": None, "disabled_ini": False}

    missing = str(tmp_path / "missing")
    assert instance.forward_launch(missing, False, names) is False
    recorder.accept = False
    assert instance.forward_launch(mod, False, names) is False

    host.close()
    assert instance.forward_launch(mod, False, names, timeout=0.2) is False
    assert instance.Host.start(Recorder(), names) is not None


@pytest.mark.parametrize(
    "request_data",
    [
        {"path": "{dir}", "disabled_ini": False},
        {"path": "{dir}", "disabled_ini": True},
        {"path": None, "disabled_ini": False},
    ],
)
def test_parse_request_accepts_only_exact_valid_shapes(request_data, tmp_path):
    request = dict(request_data)
    if request["path"] == "{dir}":
        request["path"] = str(tmp_path)
    parsed = instance.parse_request(json.dumps(request).encode())

    assert parsed == request


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'"{dir}"',
        b'{"path": "{dir}"}',
        b'{"path": "{dir}", "disabled_ini": 1}',
        b'{"path": "{dir}", "disabled_ini": "false"}',
        b'{"path": 5, "disabled_ini": false}',
        b'{"path": "", "disabled_ini": false}',
        b'{"path": "relative-dir", "disabled_ini": false}',
        b'{"path": "{dir}\\\\missing", "disabled_ini": false}',
        b'{"path": "{file}", "disabled_ini": false}',
        b'{"path": "{dir}", "disabled_ini": false, "extra": 1}',
        b'{"path": "{dir}\\u0000", "disabled_ini": false}',
        b"x" * (instance.MAX_REQUEST_BYTES + 1),
    ],
)
def test_parse_request_rejects_malformed_or_unsafe_requests(payload, tmp_path):
    file = tmp_path / "file.txt"
    file.write_text("x")
    text = payload.replace(b"{dir}", str(tmp_path).replace("\\", "\\\\").encode())
    text = text.replace(b"{file}", str(file).replace("\\", "\\\\").encode())

    assert instance.parse_request(text) is None


def test_host_rejects_invalid_oversized_and_stalled_clients_and_keeps_serving(
    names, start_host, tmp_path, monkeypatch
):
    monkeypatch.setattr(instance, "_READ_TIMEOUT_MS", 300)
    recorder = Recorder()
    start_host(recorder)

    assert raw_exchange(names, b'{"path": "relative", "disabled_ini": false}') is False
    assert raw_exchange(names, b"x" * (instance.MAX_REQUEST_BYTES + 100)) is False
    assert raw_exchange(names, b"{}") is False
    assert recorder.requests == []

    kernel = instance._load()[0]
    stalled = instance._INVALID_HANDLE
    for _ in range(100):
        stalled = kernel.CreateFileW(
            names.pipe,
            instance._GENERIC_READ_WRITE,
            0,
            None,
            instance._OPEN_EXISTING,
            instance._FILE_FLAG_OVERLAPPED,
            None,
        )
        if stalled != instance._INVALID_HANDLE:
            break
        time.sleep(0.02)
    assert stalled != instance._INVALID_HANDLE
    try:
        assert instance.forward_launch(str(tmp_path), False, names, timeout=5) is True
    finally:
        kernel.CloseHandle(stalled)
    assert recorder.requests == [{"path": str(tmp_path), "disabled_ini": False}]


def test_unresponsive_host_times_out_so_the_caller_can_start_normally(
    names, start_host, tmp_path
):
    release = threading.Event()

    def blocked(request):
        release.wait(5)
        return None

    start_host(blocked)
    try:
        assert instance.forward_launch(str(tmp_path), False, names, timeout=0.5) is False
    finally:
        release.set()


def test_pipe_is_limited_to_the_current_user(names):
    kernel = instance._load()[0]
    pipe = instance._create_pipe(names.pipe)
    try:
        dacl = instance.pipe_dacl(pipe)
    finally:
        kernel.CloseHandle(pipe)

    sid = instance._current_user_sid()
    assert dacl.startswith("D:P(A;;")
    assert dacl.endswith(";;;" + sid + ")")
    assert dacl.count("(") == 1
    assert instance.default_names().pipe.endswith("." + sid)


def test_crashed_host_leaves_nothing_that_blocks_a_new_host(names):
    first = instance.Host.start(Recorder(), names)
    assert first is not None
    first.close()

    second = instance.Host.start(Recorder(), names)
    assert second is not None
    second.close()
