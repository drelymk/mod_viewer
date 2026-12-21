"""One logical PRESENT cycle staged atomically across eligible INIs."""

import os
import tempfile
import zipfile

import pytest


from app.session import edit as edit_session
from app.mods import metadata as metadata
from app.bridge import present as present_api
from app.mods.analysis import analyze_mod_inis
from core.editing import present as present_editor
from core.editing.present import MAX_PRESENTS, SECTION_NAME
from core.mod_discovery import discover_ini_paths
from core.mod_source import ZipModSource


INI = """[Constants]
global persist $Input41 = 0
global persist $Input42 = 1

[KeyInput41]
condition = ($object_detected) && $mode == 2
key = h
type = cycle
$Input41 = 0,1

[KeyInput42]
condition = ($object_detected) && $mode == 2
key = c
type = cycle
$Input42 = 0,1,2

[TextureOverrideComponent01Position]
vb0 = ResourceComponent01Position
[TextureOverrideComponent01Texcoord]
vb1 = ResourceComponent01Texcoord
[TextureOverrideComponent01]
ib = ResourceComponent01IB
drawindexed = 3,0,0
[ResourceComponent01Position]
filename = p.buf
stride = 12
[ResourceComponent01Texcoord]
filename = t.buf
stride = 8
[ResourceComponent01IB]
filename = i.buf
format = R32_UINT
"""

SLIDER_INI = """[Constants]
global persist $currFlat = 0.5

[CustomShaderComputeShapes]
x88 = $currFlat
cs-t50 = copy ResourceComponent01Position.Base
cs-t51 = copy ResourceComponent01Position.Flat

[ResourceComponent01Position.Base]
type = Buffer
stride = 40
filename = Component01Position.buf

[ResourceComponent01Position.Flat]
type = Buffer
stride = 40
filename = Component01PositionFlat.buf
"""


def snapshots(a_hat="0", a_coat="0", b_hat="1", b_coat="1"):
    return {
        "a.ini": {"a::Input41": a_hat, "a::Input42": a_coat},
        "b.ini": {"b::Input41": b_hat, "b::Input42": b_coat},
    }


def test_capturable_variables_follow_the_selected_toggle_discovery():
    from core.ini.document import IniDocument

    doc = IniDocument.from_string(INI, path="a.ini")
    static = present_editor.capturable_variables(doc)
    assert "Input41" in static

    def fake_discovery(sections):
        return {"fake::KeyFake": {"section": "KeyFake",
                                  "vars": {"FakeVar": ["0", "1"]}}}

    selected = present_editor.capturable_variables(
        doc, toggle_discovery=fake_discovery)
    assert "FakeVar" in selected
    assert "Input41" not in selected


@pytest.fixture
def present_pair(api_root):
    folder = api_root
    paths = []
    for name in ("a.ini", "b.ini"):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(INI)
        paths.append(path)
    yield folder, paths


@pytest.fixture
def single_present_mod(api_root):
    folder = api_root
    path = os.path.join(folder, "a.ini")
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(INI)
    yield folder, path


@pytest.fixture
def slider_mod(api_root):
    folder = api_root
    path = os.path.join(folder, "slider.ini")
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(SLIDER_INI)
    yield folder, path


def test_present_lifecycle():
    with tempfile.TemporaryDirectory() as folder:
        paths = []
        for name in ("a.ini", "b.ini"):
            path = os.path.join(folder, name)
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(INI)
            paths.append(path)
        edit_session.discard(folder)
        edit_session.load_documents(folder, paths)

        _groups, _toggles, _menu, _defaults, _rules, before = analyze_mod_inis(
            paths, folder, edit_session.overrides_for(folder))
        assert (before.get("item") is None and
              [target["value"] for target in before["target_inis"]] == ["a.ini", "b.ini"]), ("one Add action targets every eligible INI")

        added = present_api.add_present(folder, "p", "shift p", snapshots())
        assert (added.get("ok") and added["result"] == {"count": 1, "files": 2}), ("Add creates one synchronized PRESENT position across both INIs")
        a_text = edit_session.peek(folder, paths[0]).to_string()
        b_text = edit_session.peek(folder, paths[1]).to_string()
        assert (f"[{SECTION_NAME}]" in a_text and f"[{SECTION_NAME}]" in b_text), ("each eligible INI receives its own reserved key section")
        assert ("$Input41 = 0" in a_text and "$Input42 = 0" in a_text and
              "$Input41 = 1" in b_text and "$Input42 = 1" in b_text), ("each section captures only the values supplied for its own INI")
        assert (all(open(path, encoding="utf-8").read() == INI for path in paths)), ("batch Add remains memory-only before Export")

        _groups, toggles, _menu, _defaults, _rules, present = analyze_mod_inis(
            paths, folder, edit_session.overrides_for(folder))
        item = present.get("item")
        assert (item and item["inis"] == ["a.ini", "b.ini"] and
              len(item["vars"]) == 4 and len(item["capture_vars"]) == 4), ("the loader combines per-INI sections into one logical PRESENT control")
        assert (all(info.get("section") != SECTION_NAME for info in toggles.values())), ("reserved sections remain excluded from KEY TOGGLE")

        appended = present_api.capture_present(
            folder, snapshots("1", "2", "0", "2"), "Present 2")
        assert (appended.get("ok") and appended["result"] == {"count": 2, "files": 2}), ("New appends the same logical position across every section")
        duplicate = present_api.capture_present(folder, snapshots(), "Present 3")
        assert (duplicate.get("duplicate_positions") == [0]), ("duplicate warnings compare the complete tuple across all INIs")

        edited = present_api.capture_present(
            folder, snapshots("1", "0", "1", "0"), "Fixture01", 1)
        assert (edited.get("ok")), ("Edit replaces the selected position in every INI")
        assert (metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) == {"1": "Fixture01"}), ("one sparse name list describes the logical cross-INI presents")
        model = {"item": {"inis": ["a.ini", "b.ini"], "count": 2}}
        metadata.hydrate_present(folder, model)
        assert (model["item"]["names"] == ["Present 1", "Fixture01"]), ("logical names hydrate independently of the participating files")

        binding = present_api.edit_present(folder, "ctrl p", "")
        assert (binding.get("ok") and all(
            "key = ctrl p" in edit_session.peek(folder, path).to_string()
            for path in paths)), ("binding edits fan out to every PRESENT key")

        removed = present_api.delete_present_position(folder, 0)
        assert (removed.get("ok") and removed["result"] == {"count": 1, "files": 2}), ("Delete removes one aligned position from every INI")
        assert (metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) == {"0": "Fixture01"}), ("custom names shift with a deleted logical position")
        assert ("error" in present_api.delete_present_position(folder, 0)), ("the only remaining position cannot be deleted")

        for index in range(1, MAX_PRESENTS):
            result = present_api.capture_present(
                folder, snapshots(str(index % 2), str(index % 3),
                                  str((index + 1) % 2), str((index + 1) % 3)),
                f"Present {index + 1}", allow_duplicate=True)
            assert (result.get("ok")), (f"logical present {index + 1} is accepted")
        blocked = present_api.capture_present(
            folder, snapshots(), "Present 11", allow_duplicate=True)
        assert ("at most 10" in blocked.get("error", "")), ("the ten-present limit is enforced across the batch")

        exported = edit_session.export(folder)
        assert (exported.get("saved") == ["a.ini", "b.ini"] and all(
            f"[{SECTION_NAME}]" in open(path, encoding="utf-8").read()
            for path in paths)), ("Export writes every participating staged INI")
        deleted = present_api.delete_present(folder)
        assert (deleted.get("ok") and all(
            f"[{SECTION_NAME}]" not in edit_session.peek(folder, path).to_string()
            for path in paths)), ("section Delete stages removal from every participating INI")
        edit_session.discard(folder)


def test_add_is_atomic_when_one_snapshot_is_missing(present_pair):
    folder, paths = present_pair
    edit_session.load_documents(folder, paths)
    failed = present_api.add_present(
        folder, "p", "", {"a.ini": {"a::Input41": "0", "a::Input42": "0"}})
    assert ("error" in failed and all(
        f"[{SECTION_NAME}]" not in edit_session.peek(folder, path).to_string()
        for path in paths)), ("a failed multi-INI Add rolls every staged document back")
    assert (not edit_session.has_pending(folder)), ("a failed PRESENT action leaves no phantom pending state")
    assert not os.path.exists(os.path.join(folder, metadata.METADATA_NAME))


def test_writable_present_metadata_rollback_restores_sidecar(
        present_pair, monkeypatch):
    folder, paths = present_pair
    edit_session.load_documents(folder, paths)
    assert present_api.add_present(folder, "p", "", snapshots()).get("ok")
    metadata.save_present_name(folder, metadata.PRESENT_NAMES_KEY, 0, "Original")
    before = [edit_session.peek(folder, path).to_string() for path in paths]

    def fail_touch(_session):
        raise RuntimeError("forced transaction failure")

    monkeypatch.setattr(edit_session, "_touch", fail_touch)
    result = present_api.capture_present(
        folder, snapshots("1", "2", "0", "2"), "Changed")

    assert "error" in result
    assert [edit_session.peek(folder, path).to_string() for path in paths] == before
    assert metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) == {
        "0": "Original"}
    assert os.path.exists(os.path.join(folder, metadata.METADATA_NAME))


def test_archive_present_metadata_rollback_restores_staged_state(
        tmp_path, monkeypatch):
    archive_path = tmp_path / "present.zip"
    original = "[KeyInput41]\nkey = h\ntype = cycle\n$Input41 = 0,1\n"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("Wrapper/mod.ini", original)
    source = ZipModSource(archive_path)
    paths = discover_ini_paths(str(archive_path), source=source)
    mod_dir = str(archive_path)

    try:
        edit_session.load_documents(mod_dir, paths, source=source)
        assert present_api.add_present(
            mod_dir, "p", "", {"mod.ini": {"Input41": "0"}}).get("ok")
        before_names = edit_session.staged_present_names(mod_dir)
        before_text = edit_session.peek(mod_dir, paths[0]).to_string()

        def fail_touch(_session):
            raise RuntimeError("forced transaction failure")

        monkeypatch.setattr(edit_session, "_touch", fail_touch)
        result = present_api.capture_present(
            mod_dir, {"mod.ini": {"Input41": "1"}}, "Changed")

        assert "error" in result
        assert edit_session.staged_present_names(mod_dir) == before_names
        assert edit_session.peek(mod_dir, paths[0]).to_string() == before_text
    finally:
        edit_session.discard(mod_dir)


def test_partial_present_is_completed_and_mismatches_are_reported(present_pair):
    folder, paths = present_pair
    edit_session.load_documents(folder, paths)

    with edit_session.transaction(folder, [paths[0]]) as transaction:
        doc = transaction.document(paths[0])
        present_editor.add(doc, "p", "", {"Input41": "0", "Input42": "0"})
        present_editor.capture(
            doc, {"Input41": "1", "Input42": "2"}, allow_duplicate=True)
    metadata.save_present_name(
        folder, metadata.PRESENT_NAMES_KEY, 1, "Alternate")

    _groups, _toggles, _menu, _defaults, _rules, partial = analyze_mod_inis(
        paths, folder, edit_session.overrides_for(folder))
    assert (partial["item"]["missing_inis"] == ["b.ini"]), ("a partial logical PRESENT identifies the eligible INIs still missing it")

    completed = present_api.add_present(folder, "ctrl p", "", snapshots())
    details = [present_editor.details(edit_session.peek(folder, path))
               for path in paths]
    assert (completed.get("ok") and all(info["count"] == 2 for info in details)), ("Complete adds the missing section with an aligned position count")
    assert (all(info["key"] == "ctrl p" for info in details) and
          details[1]["vars"] == {"Input41": ["1", "1"], "Input42": ["1", "1"]}), ("Complete shares the binding and repeats the missing INI's current snapshot")
    assert (metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) ==
          {"1": "Alternate"}), ("completing a partial PRESENT preserves its logical names")

    with edit_session.transaction(folder, [paths[0]]) as transaction:
        doc = transaction.document(paths[0])
        present_editor.capture(
            doc, {"Input41": "0", "Input42": "1"}, allow_duplicate=True)
    _groups, _toggles, _menu, _defaults, _rules, mismatched = analyze_mod_inis(
        paths, folder, edit_session.overrides_for(folder))
    assert (mismatched["item"]["count"] == 0 and
          "different position counts" in mismatched["item"]["sync_error"]), ("mismatched existing PRESENT sections load as an explicit error state")


def test_discard_restores_present_names_with_staged_position_delete(single_present_mod):
    folder, path = single_present_mod
    edit_session.load_documents(folder, [path])
    one = {"a.ini": {"Input41": "0", "Input42": "0"}}
    two = {"a.ini": {"Input41": "1", "Input42": "1"}}
    three = {"a.ini": {"Input41": "0", "Input42": "2"}}
    assert (present_api.add_present(folder, "p", "", one).get("ok")), ("discard fixture creates its first PRESENT position")
    assert (present_api.capture_present(folder, two, "B").get("ok") and
          present_api.capture_present(folder, three, "C").get("ok")), ("discard fixture creates three named positions")
    metadata.save_present_name(folder, metadata.PRESENT_NAMES_KEY, 0, "A")
    assert (not edit_session.export(folder).get("failed")), ("discard fixture exports its three-position baseline")

    assert (present_api.capture_present(folder, two, "Bee", 1).get("ok") and
          edit_session.has_pending(folder)), ("a name-only PRESENT edit remains pending even when INI text is unchanged")
    assert (edit_session.export(folder) == {"saved": [], "failed": []}), ("Export commits a name-only PRESENT edit without rewriting an INI")
    edit_session.discard(folder)
    edit_session.load_documents(folder, [path])

    assert (present_api.delete_present_position(folder, 1).get("ok") and
          metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) ==
          {"0": "A", "1": "C"}), ("staged position deletion shifts PRESENT names for preview")
    edit_session.discard(folder)
    assert (metadata.present_names(folder, metadata.PRESENT_NAMES_KEY) ==
          {"0": "A", "1": "Bee", "2": "C"}), ("discard restores the exported PRESENT name mapping")
    doc = edit_session.peek(folder, path)
    assert (present_editor.details(doc)["count"] == 3), ("discard reloads the matching three-position INI baseline")


def test_present_captures_simulated_key_with_staged_sibling_guard(api_root, monkeypatch):
    from pathlib import Path

    from app.mods import load_modules

    monkeypatch.setattr(load_modules, "pipeline_module",
                        lambda game, pipeline, slot: "xxmi_simulation")
    master = Path(api_root) / "master.ini"
    part = Path(api_root) / "part.ini"
    master.write_text("namespace = Pack\n[Constants]\nglobal $enabled = 0\n", encoding="utf-8")
    part.write_text(
        "[Constants]\nglobal $Part = 0\nglobal $pulse = 0\n"
        "[KeyPart]\nkey = k\ncondition = $\\Pack\\enabled == 1\n$pulse = 1\n"
        "[Present]\nif $pulse\n$part = 1 - $part\n$pulse = 0\nendif\n"
        "[TextureOverridePart]\nhash = 12345678\nif $part\ndraw = 3,0\nendif\n",
        encoding="utf-8")
    paths = [str(master), str(part)]
    edit_session.load_documents(api_root, paths)
    with edit_session.transaction(api_root, [str(master)]) as transaction:
        doc = transaction.document(str(master))
        doc.replace_lines(2, 3, ["global $enabled = 1"])
    result = present_api.add_present(api_root, "p", "", {"part.ini": {"Part": "1"}})
    assert result["ok"], result
    details = present_editor.details(edit_session.peek(api_root, str(part)))
    assert details["vars"] == {"Part": ["1"]}
    assert "enabled = 0" in master.read_text(encoding="utf-8")
    assert SECTION_NAME not in part.read_text(encoding="utf-8")
