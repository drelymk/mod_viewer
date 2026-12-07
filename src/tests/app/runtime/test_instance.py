import os
import threading
import uuid

import pytest

from app.runtime import instance


@pytest.mark.parametrize("data, expected", [
    (b'{"path": "C:/mods/a", "disabled_ini": true}', {"path": "C:/mods/a", "disabled_ini": True}),
    (b'{"path": null, "disabled_ini": false}', {"path": None, "disabled_ini": False}),
    (b'{"path": "C:/mods/a", "disabled_ini": 1}', None),
    (b'{"path": 5, "disabled_ini": false}', None),
    (b'{"path": "a", "disabled_ini": false, "extra": 1}', None),
    (b'["path", "disabled_ini"]', None),
    (b"not json", None),
    (b"\xff", None),
])
def test_parse_request_accepts_only_the_exact_shape(data, expected):
    assert instance.parse_request(data) == expected


@pytest.mark.skipif(os.name != "nt", reason="Windows named pipes")
def test_host_lifecycle_forwards_rejects_times_out_and_stops(tmp_path):
    name = "ModViewer.Test." + uuid.uuid4().hex
    mod = str(tmp_path)
    assert instance.forward(mod, False, name) is False

    requests = []
    applied = threading.Event()
    release = threading.Event()

    def handler(request):
        requests.append(request)
        if request["path"] == "hang":
            release.wait(5)
        return applied.set if request["path"] != "reject" else None

    stop = instance.serve(handler, name)
    assert stop is not None
    assert instance.serve(handler, name) is None

    assert instance.forward(mod, True, name) is True
    assert applied.wait(2)
    assert instance.forward(None, False, name) is True
    assert instance.forward("reject", False, name) is False
    assert requests == [
        {"path": mod, "disabled_ini": True},
        {"path": None, "disabled_ini": False},
        {"path": "reject", "disabled_ini": False},
    ]

    # A host that never answers is abandoned after the timeout.
    assert instance.forward("hang", False, name, timeout=0.3) is False
    release.set()

    stop()
    assert instance.forward(mod, False, name) is False
