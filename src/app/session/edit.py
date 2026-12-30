"""Authoritative in-memory INI session for the currently open mod.

Edits remain staged until Export, and transactions make each operation atomic.
New-toggle tracking keeps unwired additions visible and blocks Export until
they are wired or removed.
"""

from contextlib import contextmanager
from functools import wraps
from threading import RLock
import hashlib
import os
import tempfile
from datetime import datetime, timedelta
from copy import deepcopy

from core.ini.document import IniDocument, load_ini_document
from core.mod_discovery import filter_removed_ini_paths
from core.mod_source import mod_source_for_path, read_scope


class _Session:
    __slots__ = ("mod_dir", "source", "docs", "baselines", "dirty", "new_sections",
                 "present_names_baseline", "present_names", "revision", "identity",
                 "diagnostics_epoch", "diagnostics_cache", "texture_rules_cache", "coverage_cache",
                 "coverage_epoch", "ib_edits",
                 "import_buffers", "import_summary")

    def __init__(self, mod_dir, source=None):
        self.mod_dir = mod_dir
        self.source = source or mod_source_for_path(mod_dir)
        self.docs = {}          # ini basename -> authoritative in-memory IniDocument
        self.baselines = {}     # ini basename -> text last loaded/exported
        self.dirty = set()      # ini basenames whose text differs from baseline
        self.new_sections = {}  # ini basename -> {section name, ...} added via add_toggle
                                 # this session and not yet exported -- see mark_added
        self.present_names_baseline = _NO_METADATA_BASELINE
        self.present_names = _NO_METADATA_BASELINE
        self.identity = object()
        self.revision = 0
        self.diagnostics_epoch = 0
        self.diagnostics_cache = None
        self.texture_rules_cache = None
        self.coverage_cache = None
        self.coverage_epoch = 0
        self.ib_edits = {}
        self.import_buffers = {}
        self.import_summary = None


_session = None
_NO_METADATA_BASELINE = object()


def _copy_metadata_state(value):
    return value if value is _NO_METADATA_BASELINE else deepcopy(value)


class _EditTransaction:
    """Atomic mutation of one or more authoritative staged documents."""

    def __init__(self, mod_dir, paths, *, present_metadata=False):
        self.mod_dir = mod_dir
        self.sess = _get_or_create(mod_dir)
        self.present_metadata = bool(present_metadata)
        self.entries = {}
        self._revision = None
        self._diagnostics_cache = None
        self._present_baseline = _NO_METADATA_BASELINE
        self._present_names = _NO_METADATA_BASELINE
        self._metadata_on_disk = _NO_METADATA_BASELINE
        self._metadata_sidecar_exists = False
        self._metadata_mutated = False
        self._ib_edits = _clone_ib_edits(self.sess.ib_edits)
        self._import_buffers = dict(self.sess.import_buffers)
        self._import_summary = deepcopy(self.sess.import_summary)

        requested = list(paths or [])
        missing = [path for path in requested
                   if _key(mod_dir, path, source=self.sess.source)
                   not in self.sess.docs]
        if missing:
            load_documents(mod_dir, missing, source=self.sess.source)
        self._revision = self.sess.revision
        self._diagnostics_cache = self.sess.diagnostics_cache
        self._texture_rules_cache = self.sess.texture_rules_cache
        self._coverage_cache = self.sess.coverage_cache
        self._coverage_epoch = self.sess.coverage_epoch
        for path in requested:
            key = _key(mod_dir, path, source=self.sess.source)
            if key not in self.sess.docs:
                raise KeyError(f"{path!r} is not an active INI in this mod")
            doc = self.sess.docs[key]
            self.entries.setdefault(key, {
                "original": doc,
                "doc": None,
                "dirty": key in self.sess.dirty,
                "new_sections": set(self.sess.new_sections.get(key, set())),
            })
        if self.present_metadata:
            self._present_baseline = _copy_metadata_state(
                self.sess.present_names_baseline)
            self._present_names = _copy_metadata_state(self.sess.present_names)
            if not self.sess.source.read_only:
                from app.mods import metadata
                self._metadata_on_disk = metadata.all_present_names(
                    mod_dir, source=self.sess.source)
                self._metadata_sidecar_exists = os.path.isfile(
                    os.path.join(mod_dir, metadata.METADATA_NAME))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            self._commit()
        else:
            self._rollback()
        return False

    def document(self, path):
        """Edit a private draft so existing load snapshots retain their version."""
        key = _key(self.mod_dir, path, source=self.sess.source)
        try:
            entry = self.entries[key]
        except KeyError as error:
            raise KeyError(f"{path!r} is not part of this transaction") from error
        if entry["doc"] is None:
            original = entry["original"]
            entry["doc"] = IniDocument.from_string(original.to_string(), path=original.path)
        return entry["doc"]

    def stage_ib_edit(self, path, candidate, original_hash, ranges,
                      dependent_inis=()):
        """Stage disjoint byte ranges in one shared physical index buffer."""
        key = _ib_key(path)
        normalized_ranges = tuple((int(start), int(end))
                                  for start, end in ranges)
        record = self.sess.ib_edits.get(key)
        if record is not None:
            if record["original_hash"] != original_hash:
                raise ValueError("The staged index buffer baseline changed.")
            for start, end in normalized_ranges:
                if any(start < other_end and other_start < end
                       for other_start, other_end in record["ranges"]):
                    raise ValueError("Mesh edits overlap in the same index buffer.")
            record["candidate"] = bytes(candidate)
            record["ranges"].extend(normalized_ranges)
            record["dependent_inis"].update(dependent_inis)
            return
        self.sess.ib_edits[key] = {
            "path": os.path.abspath(path),
            "original_hash": original_hash,
            "candidate": bytes(candidate),
            "ranges": list(normalized_ranges),
            "dependent_inis": set(dependent_inis),
            "committed": False,
            "backup": None,
        }

    def mark_metadata_mutation(self):
        """Mark that this transaction is about to change PRESENT metadata."""
        if self.present_metadata:
            self._metadata_mutated = True

    def stage_import(self, buffers, summary):
        """Own converted bytes for this session without creating export writes."""
        self.sess.import_buffers = dict(buffers)
        self.sess.import_summary = deepcopy(summary)

    def replace_document(self, path, candidate):
        """Install a detached lossless document as part of this transaction."""
        key = _key(self.mod_dir, path, source=self.sess.source)
        if key not in self.entries or candidate.path != path:
            raise ValueError("Replacement document is outside this transaction.")
        self.entries[key]["doc"] = candidate
        # Import validates the converted model via a nested load before commit.
        # The session lock excludes other snapshots until commit or rollback.
        self.sess.docs[key] = candidate

    def _commit(self):
        try:
            for key, entry in self.entries.items():
                doc = entry["doc"]
                if doc is None:
                    continue
                self.sess.docs[key] = doc
                if doc.to_string() == self.sess.baselines[key]:
                    self.sess.dirty.discard(key)
                    self.sess.new_sections.pop(key, None)
                else:
                    self.sess.dirty.add(key)
            # A transaction is one logical user action, so derived state is
            # invalidated once even when it spans several INIs.
            _touch(self.sess)
        except BaseException:
            self._rollback()
            raise

    def _rollback(self):
        for key, entry in self.entries.items():
            self.sess.docs[key] = entry["original"]
            if entry["dirty"]:
                self.sess.dirty.add(key)
            else:
                self.sess.dirty.discard(key)
            if entry["new_sections"]:
                self.sess.new_sections[key] = set(entry["new_sections"])
            else:
                self.sess.new_sections.pop(key, None)
        self.sess.ib_edits = _clone_ib_edits(self._ib_edits)
        self.sess.import_buffers = self._import_buffers
        self.sess.import_summary = self._import_summary
        self.sess.texture_rules_cache = self._texture_rules_cache
        self.sess.coverage_cache = (self._coverage_cache
                                    if self.sess.coverage_epoch == self._coverage_epoch else None)
        if self.present_metadata:
            self.sess.present_names_baseline = _copy_metadata_state(
                self._present_baseline)
            self.sess.present_names = _copy_metadata_state(self._present_names)
            self.sess.revision = self._revision
            self.sess.diagnostics_cache = self._diagnostics_cache
            if (self._metadata_mutated
                    and self._metadata_on_disk is not _NO_METADATA_BASELINE):
                from app.mods import metadata
                metadata.restore_present_names(
                    self.mod_dir, self._metadata_on_disk)
                if not self._metadata_sidecar_exists:
                    try:
                        os.remove(os.path.join(self.mod_dir, metadata.METADATA_NAME))
                    except FileNotFoundError:
                        pass


_lock = RLock()


def _locked(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _lock:
            return function(*args, **kwargs)
    return wrapped


@contextmanager
def serialized():
    """Keep a composite session operation on one consistent version."""
    with _lock:
        yield


@contextmanager
def transaction(mod_dir, paths, *, present_metadata=False):
    """Serialize staged mutations with diagnostics snapshots."""
    with _lock, _EditTransaction(mod_dir, paths, present_metadata=present_metadata) as edit:
        yield edit


def _same_mod(mod_dir):
    return _session is not None and os.path.normpath(_session.mod_dir) == os.path.normpath(mod_dir)


def _get_or_create(mod_dir, source=None):
    global _session
    if not _same_mod(mod_dir):
        _session = _Session(mod_dir, source=source)
    elif source is not None:
        current = _session.source
        if (getattr(current, "kind", None) != getattr(source, "kind", None)
                or getattr(current, "source_path", None)
                != getattr(source, "source_path", None)):
            _session.source = source
    return _session


def _key(mod_dir, path, source=None):
    """Stable, browser-safe identity for an INI, including nested folders."""
    source = source or (getattr(_session, "source", None)
                        if _same_mod(mod_dir) else None)
    if source is not None and (source.virtual
                               or source.is_resource_reference(path)):
        return source.logical_path(path)
    return os.path.relpath(os.path.abspath(path), os.path.abspath(mod_dir)).replace(os.sep, "/")


def _touch(sess):
    """Advance the authoritative document revision and invalidate derived data."""
    sess.revision += 1
    sess.diagnostics_cache = None
    sess.texture_rules_cache = None
    sess.coverage_cache = None


def _ib_key(path):
    return os.path.normcase(os.path.abspath(path))


def _clone_ib_edits(records):
    return {
        key: {
            **record,
            "candidate": bytes(record["candidate"]),
            "ranges": list(record["ranges"]),
            "dependent_inis": set(record["dependent_inis"]),
        }
        for key, record in records.items()
    }


@_locked
def load_documents(mod_dir, ini_paths, *, source=None, documents=None):
    """Load active INIs into the session, preserving staged docs on same-mod reloads."""
    existing = _session.docs if _same_mod(mod_dir) else {}
    source = source or source_for(mod_dir) or mod_source_for_path(mod_dir)
    additions, baselines = {}, {}
    with read_scope(source):
        for path in ini_paths:
            key = _key(mod_dir, path, source=source)
            if key in existing or key in additions:
                continue
            doc = documents.get(path) if documents is not None else None
            if doc is None:
                doc = load_ini_document(path, source)
            additions[key] = doc
            baselines[key] = doc.to_string()
    sess = _get_or_create(mod_dir, source=source)
    if additions:
        sess.docs.update(additions)
        sess.baselines.update(baselines)
        _touch(sess)
    return sess


def peek(mod_dir, ini_path):
    """Return the authoritative document for a read-only query."""
    key = _key(mod_dir, ini_path)
    if not _same_mod(mod_dir) or key not in _session.docs:
        load_documents(mod_dir, [ini_path])
    return _session.docs[key]


def pending_elsewhere(mod_dir):
    """Check before selecting a different mod without a desktop switch prompt."""
    return _session is not None and not _same_mod(mod_dir) and has_pending(_session.mod_dir)


def has_pending(mod_dir):
    """True if mod_dir has at least one staged, not-yet-exported edit."""
    return (_same_mod(mod_dir)
            and (bool(_session.dirty)
                 or _session.import_summary is not None
                 or bool(_session.ib_edits)
                 or _session.present_names_baseline is not _NO_METADATA_BASELINE))


def list_documents(mod_dir):
    """Active INI basenames in stable load order."""
    if not _same_mod(mod_dir):
        return []
    active = set(document_paths(mod_dir))
    return [key for key, doc in _session.docs.items() if doc.path in active]


def document_paths(mod_dir):
    """Active paths, retaining excluded documents internally for staged Export."""
    if not _same_mod(mod_dir):
        return []
    return filter_removed_ini_paths(
        [doc.path for doc in _session.docs.values()], _session.source)


def source_for(mod_dir):
    """Return the source object owned by the active edit session."""
    return _session.source if _same_mod(mod_dir) else None


def documents_for(mod_dir):
    """Map absolute INI paths to their authoritative staged documents."""
    if not _same_mod(mod_dir):
        return {}
    return {doc.path: doc for doc in _session.docs.values()}


def current_revision(mod_dir):
    """Return the revision of the authoritative document set, or ``None``."""
    return _session.revision if _same_mod(mod_dir) else None


@_locked
def snapshot_token(mod_dir):
    """Identify one version even when a reopened folder repeats its revision."""
    return (_session.identity, _session.revision) if _same_mod(mod_dir) else None


@_locked
def cached_diagnostics(mod_dir):
    """Return a detached diagnostics report for the current revision, if any."""
    if not _same_mod(mod_dir) or _session.diagnostics_cache is None:
        return None
    revision, report = _session.diagnostics_cache
    if revision != _session.revision:
        return None
    return deepcopy(report)


@_locked
def diagnostics_snapshot(mod_dir, *, discovered=None):
    # A late scan cannot switch mods or add stale INIs to a newly opened session.
    if discovered is not None and (_session is None or (_same_mod(mod_dir) and not _session.docs)):
        paths, source, documents = discovered
        load_documents(mod_dir, paths, source=source, documents=documents)
    if not _same_mod(mod_dir):
        return None
    token = (_session, _session.revision, _session.diagnostics_epoch)
    documents = {doc.path: deepcopy(doc, {id(doc.path): doc.path})
                 for doc in _session.docs.values()}
    return token, document_paths(mod_dir), _session.source, documents


@_locked
def cache_diagnostics(mod_dir, report, token):
    """Accept only a report for the same session, revision and metadata."""
    if not _same_mod(mod_dir) or token != (
            _session, _session.revision, _session.diagnostics_epoch):
        return None
    _session.diagnostics_cache = (_session.revision, deepcopy(report))
    return report


@_locked
def cached_texture_rules(mod_dir, token, ini_paths):
    """Only reuse rules for the caller's current session, revision and selection."""
    if token is None or token != snapshot_token(mod_dir) or _session.texture_rules_cache is None:
        return None
    paths, rules = _session.texture_rules_cache
    return deepcopy(rules) if paths == tuple(ini_paths) else None


@_locked
def cache_texture_rules(mod_dir, token, ini_paths, rules):
    """A late analysis cannot publish into a different edit session."""
    if token is not None and token == snapshot_token(mod_dir):
        _session.texture_rules_cache = tuple(ini_paths), deepcopy(rules)


@_locked
def cached_component_overrides(mod_dir, token, ini_paths):
    """Reuse immutable coverage only for the same staged INI selection."""
    if token is None or token != snapshot_token(mod_dir) or _session.coverage_cache is None:
        return None
    paths, overrides, _findings = _session.coverage_cache
    return overrides if paths == tuple(ini_paths) else None


@_locked
def cached_draw_diagnostics(mod_dir, token, ini_paths):
    """Return detached draw findings for the exact diagnostics snapshot."""
    if (not _same_mod(mod_dir) or token != (
            _session, _session.revision, _session.diagnostics_epoch)
            or _session.coverage_cache is None):
        return None
    paths, _overrides, findings = _session.coverage_cache
    return deepcopy(findings) if paths == tuple(ini_paths) else None


@_locked
def component_coverage_epoch(mod_dir):
    return _session.coverage_epoch if _same_mod(mod_dir) else None


@_locked
def clear_component_coverage():
    """Release preview coverage without discarding staged documents."""
    if _session is not None:
        _session.coverage_epoch += 1
        _session.coverage_cache = None


@_locked
def cache_component_overrides(mod_dir, token, ini_paths, overrides, *, epoch, draw_diagnostics=None):
    """Reject analyses superseded by an edit or a preview transition."""
    if (token is not None and token == snapshot_token(mod_dir)
            and epoch == component_coverage_epoch(mod_dir)):
        _session.coverage_cache = (tuple(ini_paths), tuple(overrides),
                                   deepcopy(draw_diagnostics))


@_locked
def invalidate_diagnostics(mod_dir):
    """Invalidate diagnostics derived from viewer metadata without editing INIs."""
    if _same_mod(mod_dir):
        _session.diagnostics_epoch += 1
        _session.diagnostics_cache = None


def dirty_documents(mod_dir):
    """Copy of the dirty basename set for UI/API status."""
    return set(_session.dirty) if _same_mod(mod_dir) else set()


def document(mod_dir, ini_name):
    """Return a loaded document by basename, rejecting browser-made paths."""
    if not _same_mod(mod_dir):
        raise KeyError("no INI session is loaded for this mod")
    key = str(ini_name or "").replace("\\", "/")
    if (not key or os.path.isabs(key) or key.startswith("../")
            or "/../" in f"/{key}/" or key not in list_documents(mod_dir)):
        raise KeyError(f"{ini_name!r} is not an active INI in this mod")
    return key, _session.docs[key]


def editable_text(doc):
    """Browser-editor text: no BOM and normalized LF line endings."""
    text = doc.to_string()
    if doc.has_bom:
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


@_locked
def update_text(mod_dir, ini_name, text):
    """Replace loaded document text and update dirty state, preserving line endings by position."""
    key, doc = document(mod_dir, ini_name)
    normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
    if normalized == editable_text(doc):
        return False
    with transaction(mod_dir, [doc.path]) as edit:
        staged = edit.document(doc.path)
        staged.replace_lines(0, len(staged.lines), normalized.splitlines())
        tracked = _session.new_sections.get(key)
        if tracked:
            tracked.intersection_update(sec.name for sec in staged.sections)
    return True


@_locked
def mark_added(mod_dir, ini_path, section_name):
    """Track a newly added toggle until it is wired, renamed, removed, or exported."""
    sess = _get_or_create(mod_dir)
    sess.new_sections.setdefault(_key(mod_dir, ini_path), set()).add(section_name)


def rename_added(mod_dir, ini_path, old_name, new_name):
    """Keep a tracked new toggle in sync with its renamed section."""
    if old_name == new_name or not _same_mod(mod_dir):
        return
    names = _session.new_sections.get(_key(mod_dir, ini_path))
    if names and old_name in names:
        names.discard(old_name)
        names.add(new_name)


def mark_removed(mod_dir, ini_path, section_name):
    """Stop tracking a section removed via delete_toggle."""
    if not _same_mod(mod_dir):
        return
    names = _session.new_sections.get(_key(mod_dir, ini_path))
    if names:
        names.discard(section_name)


def new_sections_for(mod_dir):
    """Return toggles added this session and not yet exported; wiring is derived separately."""
    if not _same_mod(mod_dir):
        return {}
    active = set(list_documents(mod_dir))
    return {k: set(v) for k, v in _session.new_sections.items() if v and k in active}


def overrides_for(mod_dir):
    """Every loaded {ini_path: text}, used instead of disk while open."""
    if not _same_mod(mod_dir):
        return {}
    return {doc.path: doc.to_string() for doc in _session.docs.values()}


def ib_overrides_for(mod_dir):
    """Return staged physical buffer bytes for the normal load path."""
    if not _same_mod(mod_dir):
        return {}
    return {**_session.import_buffers,
            **{record["path"]: bytes(record["candidate"])
               for record in _session.ib_edits.values()}}


def import_summary_for(mod_dir):
    """Return public conversion statistics for an imported session."""
    return deepcopy(_session.import_summary) if _same_mod(mod_dir) else None


def ib_edits_for(mod_dir):
    """Return detached staged-buffer records for export and diagnostics."""
    if not _same_mod(mod_dir):
        return {}
    return _clone_ib_edits(_session.ib_edits)


@_locked
def stage_present_metadata(mod_dir):
    """Remember PRESENT names before their first staged authoring change."""
    from app.mods import metadata
    sess = _get_or_create(mod_dir)
    if sess.present_names_baseline is _NO_METADATA_BASELINE:
        source = sess.source if sess.source.read_only else None
        sess.present_names_baseline = metadata.all_present_names(
            mod_dir, source=source)
        sess.present_names = deepcopy(sess.present_names_baseline) \
            if isinstance(sess.present_names_baseline, dict) else {}


@_locked
def update_present_names(mod_dir, mutate):
    """Apply a PRESENT metadata mutation without writing a read-only source."""
    sess = _get_or_create(mod_dir)
    stage_present_metadata(mod_dir)
    data = {}
    if isinstance(sess.present_names, dict) and sess.present_names:
        data["present_names"] = deepcopy(sess.present_names)
    result = mutate(data)
    current = data.get("present_names")
    sess.present_names = deepcopy(current) if isinstance(current, dict) else {}
    _touch(sess)
    return result


def staged_present_names(mod_dir):
    """Return current staged PRESENT names, or None when none are staged."""
    if not _same_mod(mod_dir) or _session.present_names is _NO_METADATA_BASELINE:
        return None
    return deepcopy(_session.present_names)


def _restore_present_metadata(sess):
    if (sess.source.read_only
            or sess.present_names_baseline is _NO_METADATA_BASELINE):
        return
    from app.mods import metadata
    metadata.restore_present_names(sess.mod_dir, sess.present_names_baseline)


@_locked
def discard(mod_dir):
    """Drop every pending edit for mod_dir without writing anything."""
    global _session
    if _same_mod(mod_dir):
        _restore_present_metadata(_session)
        _session = None


@_locked
def export(mod_dir):
    """Save pending docs with one timestamped backup per INI.

    Failures stay pending while other documents continue.
    """
    if not _same_mod(mod_dir):
        return {"saved": [], "failed": []}
    if _session.import_summary is not None:
        return {"error": "Export for imported mods is not supported yet.",
                "saved": [], "failed": []}
    had_buffers = bool(_session.ib_edits)
    if _session.source.read_only:
        result = {
            "saved": [],
            "failed": [{"ini": key, "error":
                        "Export is unavailable for compressed mods."}
                       for key in _session.dirty],
            "error": "Export is unavailable for compressed mods.",
        }
        if had_buffers:
            result.update({"buffers_saved": [], "buffers_failed": [
                {"buffer": record["path"], "error": result["error"]}
                for record in _session.ib_edits.values()],
                "buffer_backups": []})
        return result
    if not _session.dirty and not _session.ib_edits:
        _session.present_names_baseline = _NO_METADATA_BASELINE
        _session.present_names = _NO_METADATA_BASELINE
        return {"saved": [], "failed": []}

    saved, failed = [], []
    buffers_saved, buffers_failed, buffer_backups = [], [], []
    blocked_inis = set()
    for record in list(_session.ib_edits.values()):
        if record["committed"]:
            try:
                if _sha256(_read_bytes(record["path"])) != _sha256(
                        record["candidate"]):
                    raise ValueError(
                        "The committed index buffer changed outside the viewer.")
            except Exception as error:
                buffers_failed.append({"buffer": record["path"],
                                       "error": str(error)})
                blocked_inis.update(record["dependent_inis"])
            continue
        try:
            path = record["path"]
            current = _read_bytes(path)
            if _sha256(current) != record["original_hash"]:
                raise ValueError("The index buffer changed outside the viewer.")
            backup = _write_buffer_backup(path, current)
            if _sha256(_read_bytes(path)) != record["original_hash"]:
                raise ValueError("The index buffer changed outside the viewer.")
            _atomic_replace_buffer(path, record["candidate"],
                                    record["original_hash"])
            record["committed"] = True
            record["backup"] = backup
            buffers_saved.append(path)
            buffer_backups.append(backup)
        except Exception as error:
            buffers_failed.append({"buffer": record["path"],
                                   "error": str(error)})
            blocked_inis.update(record["dependent_inis"])
    for key in [name for name in _session.docs if name in _session.dirty]:
        if key in blocked_inis:
            continue
        doc = _session.docs[key]
        try:
            doc.save()
            saved.append(key)
            _session.baselines[key] = doc.to_string()
            _session.dirty.discard(key)
            _session.new_sections.pop(key, None)
        except Exception as e:
            failed.append({"ini": key, "error": str(e)})
    for key, record in list(_session.ib_edits.items()):
        if record["committed"] and not any(
                ini in _session.dirty for ini in record["dependent_inis"]):
            _session.ib_edits.pop(key, None)
    if not _session.dirty and not _session.ib_edits:
        _session.present_names_baseline = _NO_METADATA_BASELINE
        _session.present_names = _NO_METADATA_BASELINE
    result = {"saved": saved, "failed": failed}
    if had_buffers:
        result.update({"buffers_saved": buffers_saved,
                       "buffers_failed": buffers_failed,
                       "buffer_backups": buffer_backups})
    return result


def _read_bytes(path):
    with open(path, "rb") as stream:
        return stream.read()


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _write_buffer_backup(path, data):
    directory = os.path.dirname(path)
    stem, extension = os.path.splitext(os.path.basename(path))
    moment = datetime.now()
    for _index in range(10000):
        backup = os.path.join(
            directory, f"{stem}-{moment.strftime('%Y%m%d%H%M%S')}{extension}")
        try:
            with open(backup, "xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            return backup
        except FileExistsError:
            moment += timedelta(seconds=1)
    raise OSError("Could not create a unique index-buffer backup name.")


def _atomic_replace_buffer(path, candidate, original_hash):
    directory = os.path.dirname(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.",
                                     suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(candidate)
            stream.flush()
            os.fsync(stream.fileno())
        if len(candidate) != os.path.getsize(path):
            raise ValueError("The staged index buffer changed length.")
        if _sha256(_read_bytes(path)) != original_hash:
            raise ValueError("The index buffer changed outside the viewer.")
        if _sha256(_read_bytes(temporary)) != _sha256(candidate):
            raise ValueError("The temporary index buffer could not be verified.")
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
