"""Bridge cycle-toggle CRUD and Record operations.

Edits stay staged in the session until Export. Public functions return error
dictionaries across the JS bridge and log unexpected failures.
"""

import os
import traceback

from core.mod_discovery import discover_ini_paths
from core.mod_source import mod_source_for_path
from core.ini.document import load_ini_document
from core.ini.health import _normalized_key_chord as _binding_identity
from core.editing import record as record_editor
from core.editing import toggle as te
from core.editing import menu as menu_editor
from core.ini.sections import sections_from_document
from app.mods.analysis import (
    analyze_mod_inis, build_mod_ini_snapshot, toggle_discovery_for_documents)
from app.mods import loader as mod_loader
from app.session import edit as edit_session


class _RecordVerificationFailure(Exception):
    def __init__(self, mismatches):
        self.mismatches = mismatches
        super().__init__("record verification failed")


def _unexpected_error():
    traceback.print_exc()
    return {"error": "Unexpected backend error. See the application log for details."}


def _toggle_error(error):
    payload = {"error": str(error)}
    if str(error).startswith("removing these values would orphan existing gates"):
        payload["error_code"] = "orphan_existing_gates"
    return payload


def _record_error(error):
    return {"error": "the rewritten gating didn't match what was recorded, so "
                     "the pending change was discarded; nothing was changed "
                     f"(first mismatch: {error.mismatches[0]})",
            "mismatches": error.mismatches}


def _record_and_verify(path, doc, ini_rel, section_name, position_lines,
                       target_lines, *, require_all=False):
    result = record_editor.record_toggle(
        doc, section_name, position_lines, target_lines, target_ini=ini_rel)
    if require_all and result["skipped"]:
        raise te.ToggleEditError(
            "Can't create toggle: not every selected draw can be wired safely "
            f"({result['skipped'][0]['reason']})")
    mismatches = record_editor.verify_recording(path, result, text=doc.to_string())
    result.pop("verify", None)
    if mismatches:
        raise _RecordVerificationFailure(mismatches)
    return result


def _ini_path(mod_dir, ini_rel):
    """Resolve a payload's relative ini name back to an absolute path,
    constrained to actually be one of this mod folder's own ini files (never
    an arbitrary path the JS side might pass in)."""
    paths = edit_session.document_paths(mod_dir)
    source = edit_session.source_for(mod_dir) or mod_source_for_path(mod_dir)
    paths = paths or discover_ini_paths(mod_dir, source=source)
    candidates = {(
        source.logical_path(p)
        if source.is_resource_reference(p)
        else os.path.relpath(p, mod_dir).replace(os.sep, "/")): p
        for p in paths}
    name = str(ini_rel or "").replace("\\", "/")
    path = candidates.get(name)
    if path is None:
        raise te.ToggleEditError(f"{ini_rel!r} is not an ini file in this mod folder")
    return path


def _last_assign(sec, key_name):
    """Return the last matching assignment, or an empty string."""
    value = ""
    for line in sec.lines:
        k, sep, v = line.text.partition("=")
        if sep and k.strip().lower() == key_name:
            value = v.strip()
    return value


def list_source_inis(mod_dir):
    """List source INIs for the add-toggle selector, including files without existing toggles."""
    paths = edit_session.document_paths(mod_dir)
    source = edit_session.source_for(mod_dir) or mod_source_for_path(mod_dir)
    paths = paths or discover_ini_paths(mod_dir, source=source)
    return [{"value": (source.logical_path(p)
                        if source.is_resource_reference(p)
                        else os.path.relpath(p, mod_dir).replace(os.sep, "/")),
             "label": (source.logical_path(p)
                        if source.is_resource_reference(p)
                        else os.path.relpath(p, mod_dir).replace(os.sep, "/"))}
            for p in paths]


def next_toggle_key(mod_dir):
    """Choose the first unused generated binding across the staged mod."""
    used = set()
    for ini in list_source_inis(mod_dir):
        doc = edit_session.peek(mod_dir, _ini_path(mod_dir, ini["value"]))
        for section in doc.sections:
            if not section.name.lower().startswith("key"):
                continue
            for line in section.lines:
                key, sep, value = line.text.partition("=")
                if sep and key.strip().lower() in {"key", "back"}:
                    used.add(_binding_identity(value.strip()))
    groups = ("no_ctrl no_Shift no_alt", "ctrl no_Shift no_alt",
              "no_ctrl Shift no_alt", "no_ctrl no_Shift alt",
              "ctrl no_Shift alt", "ctrl Shift no_alt", "ctrl Shift alt")
    for group in groups:
        for character in ("'", "l", "p", ";", "o", "[", "]"):
            binding = f"{group} {character}"
            if _binding_identity(binding) not in used:
                return {"key": binding}
    return {"key": ""}


def _require_editable(mod_dir, doc, section_name):
    documents = (edit_session.peek(mod_dir, path)
                 for path in edit_session.document_paths(mod_dir))
    discover = toggle_discovery_for_documents(documents)
    for entry in discover(sections_from_document(doc)).values():
        if entry["section"].casefold() == section_name.casefold() and entry.get("readonly"):
            raise te.ToggleEditError("This toggle is read-only")


@edit_session.serialized()
def get_toggle_details(mod_dir, ini_rel, section_name):
    """Read toggle details from staged state when available; otherwise read from disk."""
    try:
        path = _ini_path(mod_dir, ini_rel)
        doc = edit_session.documents_for(mod_dir).get(path)
        if doc is None:
            doc = load_ini_document(path, getattr(path, "source", None))
        sec = te.find_cycle_section(doc, section_name)
        label = section_name[3:] if section_name[:3].lower() == "key" else section_name
        return {"ok": True, "name": label,
                "key": _last_assign(sec, "key"), "back": _last_assign(sec, "back"),
                "vars": te.cycle_vars(sec)}
    except te.ToggleEditError as e:
        return _toggle_error(e)
    except Exception:
        return _unexpected_error()


def _run(mod_dir, ini_rel, fn, update_tracking=None, section_name=None):
    """Run one mutation in a session transaction.

    Stage tracking alongside the text so both commit or roll back together.
    """
    try:
        path = _ini_path(mod_dir, ini_rel)
        with edit_session.transaction(mod_dir, [path]) as transaction:
            doc = transaction.document(path)
            if section_name:
                _require_editable(mod_dir, doc, section_name)
            result = fn(doc)
            if update_tracking is not None:
                update_tracking(path, result)
        return {"ok": True, "result": result, "pending": True}
    except _RecordVerificationFailure as e:
        return _record_error(e)
    except te.ToggleEditError as e:
        return _toggle_error(e)
    except Exception:
        return _unexpected_error()


def add_toggle(mod_dir, ini_rel, name, key_combo, var, values, options=None):
    options = options or {}
    def add(doc):
        targets = options.get("record_targets")
        if targets is not None:
            if not isinstance(targets, list) or not targets:
                raise te.ToggleEditError("Create Toggle needs selected authored draws")
            if [str(value) for value in values] != ["0", "1"]:
                raise te.ToggleEditError("Create Toggle requires values 0,1")
            if str(options.get("default")) != "0":
                raise te.ToggleEditError("Create Toggle requires default 0")
        section = te.add_toggle(
            doc, name, key_combo, var, values,
            default=options.get("default"), back_combo=options.get("back_combo"))
        if targets is not None:
            _record_and_verify(
                doc.path, doc, ini_rel, section,
                {0: sorted({int(target["line"]) for target in targets}), 1: []},
                targets, require_all=True)
        return section

    return _run(mod_dir, ini_rel, add,
        update_tracking=lambda path, result: edit_session.mark_added(mod_dir, path, result))


def edit_toggle(mod_dir, ini_rel, section_name, changes=None):
    changes = changes or {}
    return _run(mod_dir, ini_rel, lambda doc: te.edit_toggle(
        doc, section_name,
        new_name=changes.get("new_name"),
        key_combo=changes.get("key_combo"),
        back_combo=changes.get("back_combo"),
        var_values=changes.get("var_values"),
        allow_value_conflicts=bool(changes.get("allow_value_conflicts"))),
        section_name=section_name,
        update_tracking=lambda path, result: edit_session.rename_added(mod_dir, path, section_name, result))


def delete_toggle(mod_dir, ini_rel, section_name):
    def update_tracking(path, result):
        for removed in result["sections_removed"]:
            edit_session.mark_removed(mod_dir, path, removed)
    return _run(mod_dir, ini_rel, lambda doc: te.delete_toggle(doc, section_name),
                update_tracking=update_tracking, section_name=section_name)


def delete_menu_toggles(mod_dir):
    """Stage mod-wide clickable-menu removal as one atomic INI edit."""
    try:
        source = edit_session.source_for(mod_dir) or mod_source_for_path(mod_dir)
        if source.read_only:
            raise te.ToggleEditError("Menu deletion is unavailable for compressed mods")
        paths = edit_session.document_paths(mod_dir) or discover_ini_paths(mod_dir, source=source)
        reports = []
        with edit_session.transaction(mod_dir, paths) as transaction:
            documents = {path: transaction.document(path) for path in paths}
            snapshot = build_mod_ini_snapshot(paths, mod_dir, documents, source=source,
                                              require_documents=True)
            analysis = analyze_mod_inis(snapshot)
            controllers = {path: set() for path in paths}
            targets = {path: set() for path in paths}
            for entry in analysis.menu.values():
                if entry.get("edit_source_var"):
                    controllers[entry["ini_path"]].add(entry["edit_source_var"])
                    targets[entry["edit_target_ini"]].add(entry["edit_target_var"])
            for path, doc in documents.items():
                before = doc.to_string()
                report = menu_editor.delete_menu(doc, controllers=controllers[path], variables=targets[path])
                report["changed"] = doc.to_string() != before
                reports.append((path, report))
                for section in report["sections_removed"]:
                    edit_session.mark_removed(mod_dir, path, section)
        return {"ok": True, "pending": True, "result": {
            "controls_removed": sum(report["controls_removed"] for _, report in reports),
            "files": sum(report["changed"] for _, report in reports),
        }}
    except te.ToggleEditError as error:
        return _toggle_error(error)
    except Exception:
        return _unexpected_error()


# -- export / discard -------------------------------------------------------

def has_pending_changes(mod_dir):
    """True if mod_dir has at least one staged, not-yet-exported edit."""
    return edit_session.has_pending(mod_dir)


@edit_session.serialized()
def export_changes(mod_dir):
    """Export pending edits, refusing while a newly added toggle is unwired."""
    source = edit_session.source_for(mod_dir) or mod_source_for_path(mod_dir)
    if source.read_only:
        return {"error": "Export is unavailable for compressed mods."}
    pending_new = edit_session.new_sections_for(mod_dir)
    if pending_new:
        snapshot = build_mod_ini_snapshot(
            edit_session.document_paths(mod_dir), mod_dir,
            edit_session.documents_for(mod_dir), source=source,
            require_documents=True)
        unwired = mod_loader.unwired_pending_sections(
            snapshot, pending_new)
        if unwired:
            names = ", ".join(f"{sec} ({ini})" for ini, secs in unwired.items() for sec in secs)
            return {"error": "Can't export yet: newly-added toggle(s) aren't wired to any "
                              f"mesh — Record or delete them first: {names}",
                    "unwired": unwired}
    return edit_session.export(mod_dir)


def discard_changes(mod_dir):
    """Drop every pending edit for mod_dir without writing anything."""
    edit_session.discard(mod_dir)
    return {"ok": True}


# -- record mode ------------------------------------------------------------

def get_record_positions(mod_dir, ini_rel, section_name):
    """Return the full cycle length and writable vars for Record using staged state when present."""
    try:
        path = _ini_path(mod_dir, ini_rel)
        doc = edit_session.peek(mod_dir, path)
        _require_editable(mod_dir, doc, section_name)
        writable, positions = record_editor.writable_cycle_vars(doc, section_name)
        return {"ok": True, "positions": positions, "vars": sorted(writable)}
    except te.ToggleEditError as e:
        return {"error": str(e)}
    except Exception:
        return _unexpected_error()


def record_toggle(mod_dir, ini_rel, section_name, position_lines, target_lines):
    """Stage a Record rewrite and verify it; roll back if verification fails."""
    try:
        path = _ini_path(mod_dir, ini_rel)
        with edit_session.transaction(mod_dir, [path]) as transaction:
            doc = transaction.document(path)
            _require_editable(mod_dir, doc, section_name)
            result = _record_and_verify(
                path, doc, ini_rel, section_name, position_lines, target_lines)
        return {"ok": True, "result": result, "pending": True}
    except _RecordVerificationFailure as exc:
        return _record_error(exc)
    except te.ToggleEditError as e:
        return {"error": str(e)}
    except Exception:
        return _unexpected_error()
