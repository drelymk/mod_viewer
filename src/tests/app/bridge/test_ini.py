"""Authoritative in-memory INI text API and its Export-only write boundary."""

import glob
import os
import tempfile
from contextlib import nullcontext
from datetime import datetime

import pytest

from app.session import edit as edit_session
from app.bridge import ini as ini_api
from app.bridge import toggle as toggle_api


INI = """[Constants]
global persist $Mode = 0

[KeyMode]
key = 1
type = cycle
$Mode = 0,1
"""


def exercise_session(folder=None):
    manager = tempfile.TemporaryDirectory() if folder is None else nullcontext(folder)
    with manager as folder:
        first = os.path.join(folder, "a.ini")
        second = os.path.join(folder, "b.ini")
        with open(first, "w", encoding="utf-8", newline="") as stream:
            stream.write(INI.replace("\n", "\r\n"))
        with open(second, "w", encoding="utf-8", newline="") as stream:
            stream.write("[ResourceThing]\nfilename = thing.buf\n")

        edit_session.discard(folder)
        edit_session.load_documents(folder, [first, second])
        listed = ini_api.list_inis(folder)
        assert ([item["value"] for item in listed] == ["a.ini", "b.ini"]), ("all active INIs are listed in stable order")

        original_disk = open(first, "rb").read()
        unchanged = ini_api.update_text(folder, "a.ini", INI)
        assert (unchanged.get("changed") is False and not unchanged.get("pending")), ("applying normalized text is a no-op for a CRLF file")

        edited = INI.replace("key = 1", "key = 7")
        result = ini_api.update_text(folder, "a.ini", edited)
        assert (result.get("ok") and result.get("pending")), ("editor changes become pending in memory")
        assert (open(first, "rb").read() == original_disk), ("editor Apply does not alter the physical INI")

        with open(first, "w", encoding="utf-8", newline="") as stream:
            stream.write(INI.replace("key = 1", "key = 9"))
        edit_session.load_documents(folder, [first, second])
        memory = ini_api.get_text(folder, "a.ini")
        assert ("key = 7" in memory.get("text", "") and "key = 9" not in memory.get("text", "")), ("same-mod reload keeps the authoritative memory version")

        toggle = toggle_api.edit_toggle(folder, "a.ini", "KeyMode", {"key_combo": "8"})
        memory = ini_api.get_text(folder, "a.ini")
        assert (toggle.get("ok") and "key = 8" in memory.get("text", "")), ("toggle editing mutates the same memory version")

        assert ("error" in ini_api.get_text(folder, "..\\a.ini")), ("browser-supplied paths outside the active list are rejected")

        second_before = open(second, "rb").read()
        exported = edit_session.export(folder)
        assert (exported == {"saved": ["a.ini"], "failed": []}), ("Export writes only the dirty in-memory document")
        assert (b"key = 8" in open(first, "rb").read()), ("Export copies final shared memory content to disk")
        assert (open(second, "rb").read() == second_before and not glob.glob(second + "_*.BAK")), ("an unchanged INI is neither written nor backed up")
        assert (ini_api.get_text(folder, "a.ini").get("dirty") is False and
              "a.ini" in [item["value"] for item in ini_api.list_inis(folder)]), ("export keeps the memory document loaded and marks it clean")
        edit_session.discard(folder)


def exercise_nested_duplicate_names(folder=None):
    manager = tempfile.TemporaryDirectory() if folder is None else nullcontext(folder)
    with manager as folder:
        first = os.path.join(folder, "one", "mod.ini")
        second = os.path.join(folder, "two", "mod.ini")
        os.makedirs(os.path.dirname(first))
        os.makedirs(os.path.dirname(second))
        with open(first, "w", encoding="utf-8") as stream:
            stream.write(INI.replace("key = 1", "key = 3"))
        with open(second, "w", encoding="utf-8") as stream:
            stream.write(INI.replace("key = 1", "key = 4"))

        edit_session.load_documents(folder, [first, second])
        listed = [item["value"] for item in ini_api.list_inis(folder)]
        assert (listed == ["one/mod.ini", "two/mod.ini"]), ("nested duplicate basenames keep distinct relative identities")
        changed = ini_api.update_text(
            folder, "two/mod.ini", INI.replace("key = 1", "key = 8"))
        assert (changed.get("ok") and "key = 3" in ini_api.get_text(
            folder, "one/mod.ini").get("text", "")), ("editing one nested duplicate does not target the other")
        assert [row["dirty"] for row in ini_api.list_inis(folder)] == [False, True]
        exported = edit_session.export(folder)
        assert (exported == {"saved": ["two/mod.ini"], "failed": []}), ("nested export reports and saves the relative INI identity")
        edit_session.discard(folder)


def test_ini_api_session(api_root):
    exercise_session(api_root)


def test_ini_api_nested_duplicate_names(api_root):
    exercise_nested_duplicate_names(api_root)


def test_failed_batch_load_preserves_selection_and_revision(api_root, tmp_path):
    first, second, missing = (tmp_path / name for name in ("first.ini", "second.ini", "missing.ini"))
    first.write_bytes(b"; first")
    second.write_bytes(b"; second")
    edit_session.load_documents(api_root, [str(first)])
    token = edit_session.snapshot_token(api_root)
    with pytest.raises(FileNotFoundError):
        edit_session.load_documents(api_root, [str(second), str(missing)])
    assert edit_session.document_paths(api_root) == [str(first)]
    assert edit_session.snapshot_token(api_root) == token


def test_failed_transaction_restores_dirty_and_new_section_state(api_root):
    path = os.path.join(api_root, "a.ini")
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(INI)
    edit_session.load_documents(api_root, [path])
    edit_session.update_text(api_root, "a.ini", INI.replace("key = 1", "key = 2"))
    edit_session.mark_added(api_root, path, "KeyPending")
    before_text = edit_session.peek(api_root, path).to_string()
    before_dirty = edit_session.dirty_documents(api_root)
    before_new = edit_session.new_sections_for(api_root)

    try:
        with edit_session.transaction(api_root, [path]) as transaction:
            transaction.document(path).replace_lines(0, 1, ["[Changed]"])
            raise RuntimeError("forced transaction failure")
    except RuntimeError:
        pass

    assert edit_session.peek(api_root, path).to_string() == before_text
    assert edit_session.dirty_documents(api_root) == before_dirty
    assert edit_session.new_sections_for(api_root) == before_new


def test_rapid_exports_keep_each_original_and_leave_existing_temp(api_root, tmp_path, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls):
            return cls(2025, 1, 1)

    monkeypatch.setattr("core.ini.document.datetime", FixedClock)
    path = tmp_path / "a.ini"
    occupied = tmp_path / "a.ini.tmp"
    occupied.write_bytes(b"unrelated")
    path.write_bytes(INI.encode())
    edit_session.load_documents(api_root, [str(path)])
    for key in ("2", "3"):
        edit_session.update_text(api_root, path.name, INI.replace("key = 1", "key = " + key))
        assert edit_session.export(api_root) == {"saved": [path.name], "failed": []}
    assert [p.read_bytes() for p in sorted(tmp_path.glob("a.ini_*.BAK"))] == [
        INI.encode(), INI.replace("key = 1", "key = 2").encode()]
    assert occupied.read_bytes() == b"unrelated"


def test_failed_ini_replace_keeps_only_failed_document_pending(api_root, tmp_path, monkeypatch):
    first, second = tmp_path / "a.ini", tmp_path / "b.ini"
    for path in (first, second):
        path.write_bytes(INI.encode())
    edit_session.load_documents(api_root, [str(first), str(second)])
    edited = INI.replace("key = 1", "key = 2")
    for path in (first, second):
        edit_session.update_text(api_root, path.name, edited)
    replace = os.replace

    def fail_first(source, target):
        if target == str(first):
            raise OSError("injected failure")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_first)
        result = edit_session.export(api_root)
    assert result["saved"] == ["b.ini"]
    assert [entry["ini"] for entry in result["failed"]] == ["a.ini"]
    assert first.read_bytes() == INI.encode() and second.read_bytes() == edited.encode()
    assert not list(tmp_path.glob("*.tmp"))
    assert edit_session.export(api_root) == {"saved": ["a.ini"], "failed": []}
    assert first.read_bytes() == edited.encode()
