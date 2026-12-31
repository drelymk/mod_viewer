"""Game textures for Unity props (ZZZ and Genshin), with texture roles learned from the captured body.

Renderers route to a native mesh only through their complete ordered bone paths and an
Animator Avatar among the verified copies (the facial-routing proof). Which material
slot feeds which viewer role is learned, not assumed: a slot takes a role only when its
top mip is byte-identical to a captured texture of that role on a proven body part,
and no other slot or role competes. Prop textures then come from those slots of the
prop's own routed materials, which must agree on each texture's content.
"""

from collections import Counter
import hashlib
import json
from pathlib import Path
import zlib

from app.assets.metadata import entries
from app.assets.texture_rows import row_role

from . import unity_dds, unity_index
from .runtime import ExtractionCancelled, check_cancelled

CAPTURED_ROLES = frozenset({"diffuse", "light_map", "material_map"})
MAX_TEXTURE_READS = 192
MAX_RENDERERS = 8
MAX_COPIES = 4
MAX_CONTEXT_READS = 256


class Reader:
    """Cached native reads for one extraction's props: routed renderers, renderer reads and
    textures (a texture keeps only its top mip, and differing copies resolve to None)."""

    def __init__(self, client, index, cancel, route=None):
        self.client, self.index, self.files, self.cancel = client, index, getattr(index, "files", {}), cancel
        # A game may route renderers itself: route(chosen, mesh, source identity) -> renderer rows.
        self.route = route
        self.cache, self.reads, self.routes, self.avatars = {}, 0, None, None
        self.routed_rows, self.renderer_reads = {}, {}
        self.failures = {}

    def routed(self, chosen, mesh, source):
        """The renderer rows proven to draw ``mesh`` (the game's ``route`` or :func:`renderers`)."""
        if source not in self.routed_rows:
            check_cancelled(self.cancel)
            self.routed_rows[source] = self.route(chosen, mesh, source) if self.route else renderers(self, chosen, mesh)
        return self.routed_rows[source]

    def renderer(self, row):
        """One renderer row's native read, or None when it cannot be read."""
        key = unity_index.identity(row)
        if key not in self.renderer_reads:
            check_cancelled(self.cancel)
            try:
                value = self.client.read(row)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError):
                value = None
            self.renderer_reads[key] = value if isinstance(value, dict) else None
        return self.renderer_reads[key]

    def locate(self, owner, pointer):
        if not isinstance(pointer, dict) or not isinstance(pointer.get("cab"), str) or type(pointer.get("path_id")) is not int:
            return []
        if "file_ordinal" in pointer:
            return [dict(block=owner["block"], offset=pointer["offset"], cab=pointer["cab"],
                         file_ordinal=pointer["file_ordinal"], path_id=pointer["path_id"])]
        return [dict(block=block, offset=offset, cab=cab, file_ordinal=ordinal, path_id=pointer["path_id"])
                for block, offset, ordinal, cab in self.files.get(pointer["cab"].casefold(), [])]

    def read(self, locator):
        key = unity_index.identity(locator)
        if key not in self.cache:
            check_cancelled(self.cancel)
            if self.reads >= MAX_TEXTURE_READS:
                raise ValueError("The prop materials need too many texture reads.")
            self.reads += 1
            try:
                value = self.client.read(locator)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError):
                value = None
            if isinstance(value, dict) and isinstance(value.get("file"), str):
                value = self._image(key, value)
            self.cache[key] = value
        return self.cache[key]

    def _image(self, key, value):
        file = Path(self.client.work) / Path(value["file"]).name
        try:
            fmt = value.get("format")
            if type(fmt) is not int or any(type(value.get(k)) is not int or not 0 < value[k] <= unity_dds.MAX_DIMENSION
                                           for k in ("width", "height")):
                self.failures[key] = dict(reason="invalid-metadata")
                return None
            if fmt not in unity_dds.FORMATS:
                self.failures[key] = dict(reason="unsupported-format", format=fmt)
                return None
            size = unity_dds.mip0_size(value["width"], value["height"], fmt)
            with file.open("rb") as stream:
                data = stream.read(min(size, file.stat().st_size))
            if len(data) != size:
                self.failures[key] = dict(reason="truncated", format=fmt, expected=size, actual=len(data))
                return None
            return {**value, "data": data}
        except OSError:
            self.failures[key] = dict(reason="image-read-failed")
            return None
        finally:
            file.unlink(missing_ok=True)

    def _agreed(self, owner, pointer, comparable):
        copies = self.locate(owner, pointer)
        if not 1 <= len(copies) <= MAX_COPIES:
            return None, None
        values = [self.read(copy) for copy in copies]
        if any(value is None for value in values) or len({comparable(value) for value in values}) != 1:
            return None, None
        return copies[0], values[0]

    def material(self, owner, entry, compare=("textures",)):
        """A routed renderer's material description and its locator (for its texture pointers).

        Copies of an off-bundle material must agree on every field named in *compare*, or on whatever
        *compare* (a function of the description) returns."""
        if "textures" in entry:
            # The native read already described this in-bundle material.
            return self.locate(owner, entry["pointer"])[0], entry
        comparable = compare if callable(compare) else (
            lambda value: json.dumps([value.get(field) for field in compare], sort_keys=True))
        locator, value = self._agreed(owner, entry.get("pointer"), comparable)
        return (locator, value) if isinstance(value, dict) and isinstance(value.get("textures"), list) else (None, None)

    def texture(self, owner, pointer):
        return self._agreed(owner, pointer, lambda value: (value["format"], value["width"], value["height"], value["data"]))[1]

    def texture_failure(self, owner, pointer):
        """Explain a failed agreement using only the already attempted reads."""
        copies = self.locate(owner, pointer)
        if not copies:
            return dict(reason="unresolved-reference")
        if len(copies) > MAX_COPIES:
            return dict(reason="copy-limit", copies=len(copies))
        for copy in copies:
            key = unity_index.identity(copy)
            if self.cache.get(key) is None:
                return self.failures.get(key, dict(reason="native-read-failed"))
        return dict(reason="conflicting-copies", copies=len(copies),
                    formats=sorted({self.cache[unity_index.identity(c)]["format"] for c in copies}))


def _routing(reader):
    """One pass over the index: renderers keyed by their CRC32 bone paths, and Avatar rows."""
    if reader.routes is None:
        routes, avatars = {}, {}
        for row in reader.index:
            if row["type"] == "Avatar":
                avatars.setdefault(("Avatar", row["cab"].casefold(), row["path_id"]), []).append(row)
            renderer = row.get("renderer") if row["type"] == "SkinnedMeshRenderer" else None
            bones = renderer.get("bone_paths") if isinstance(renderer, dict) else None
            if (not isinstance(renderer.get("path") if renderer else None, str) or not isinstance(bones, list)
                    or not bones or any(not isinstance(bone, str) for bone in bones)):
                continue
            routes.setdefault(tuple(zlib.crc32(bone.encode("utf-8")) for bone in bones), []).append(row)
        reader.routes, reader.avatars = routes, avatars
    return reader.routes, reader.avatars


def renderers(reader, chosen, mesh):
    """Renderer rows proven to draw ``mesh`` under one of the verified Avatar copies."""
    hashes = mesh.get("bone_hashes")
    if not isinstance(hashes, list) or not hashes:
        return []
    routes, avatars = _routing(reader)
    paths = {bone["hash"] for bone in chosen["avatar"]["bones"]}
    found, by_identity = [], None
    for row in routes.get(tuple(hashes), ()):
        renderer = row["renderer"]
        if zlib.crc32(renderer["path"].encode("utf-8")) not in paths:
            continue
        sources = unity_index.references(avatars, row, renderer.get("avatar"), "Avatar")
        if sources and not sources <= chosen["avatar_sources"]:
            by_identity = by_identity or {unity_index.identity(item): item for items in avatars.values() for item in items}
            sources = _current_copy(getattr(reader.client, "root", None), [by_identity[source] for source in sources])
        if sources and sources <= chosen["avatar_sources"]:
            found.append(row)
    return sorted(found, key=unity_index.identity)


def _current_copy(root, rows):
    """The one copy of a referenced Avatar object in the most recently written block, else nothing.

    An install can keep outdated versions of one Avatar object beside the current one; the
    newest block's version is the one the game uses (as in the Avatar proof itself)."""
    times = [unity_index.block_time(root, row) for row in rows]
    if None in times or times.count(max(times)) != 1:
        return set()
    return {unity_index.identity(rows[times.index(max(times))])}


def _named_segments(name, rows):
    """{renderer object name: 2 for the exact name, 1 for a legacy ``..._Model_<name>``} that ``name`` matches."""
    result = {}
    for row in rows:
        segment = row["renderer"]["path"].rsplit("/", 1)[-1]
        if segment and (name == segment or name.endswith("_Model_" + segment)):
            result[segment] = max(result.get(segment, 0), 2 if name == segment else 1)
    return result


def alternates(reader, chosen, candidates):
    """{name: reason} of the candidates to drop as another outfit's meshes.

    ``candidates`` holds proven props as (name, mesh, source identity), one per name. Renderers
    route by complete bone-path tuples, so candidates compete exactly when they route to the
    same renderers. A name only breaks that tie: for each renderer object name, the candidates
    matching it best (see ``_named_segments``: the exact name over a legacy ``..._Model_<name>``
    copy) stay, and a competitor matching none of its renderers best is dropped; a group whose
    renderers no candidate names is unchanged. A candidate no verified renderer routes to is
    never drawn by the captured outfit's prefabs (another outfit's piece with its own bone
    list), so it is dropped without consulting names.
    """
    groups, result = {}, {}
    for name, mesh, source in candidates:
        rows = reader.routed(chosen, mesh, source)
        if not rows:
            result[name] = "The captured outfit's renderers never draw the mesh."
            continue
        groups.setdefault(frozenset(unity_index.identity(row) for row in rows), []).append((name, rows))
    for group in groups.values():
        named = {name: _named_segments(name, rows) for name, rows in group}
        best = {}
        for segments in named.values():
            for segment, strength in segments.items():
                best[segment] = max(best.get(segment, 0), strength)
        if len(group) < 2 or not best:
            continue
        for name, segments in named.items():
            if not any(strength == best[segment] for segment, strength in segments.items()):
                result[name] = ("Another copy of the mesh its renderer is named for is kept." if segments else
                                "Another outfit's mesh: the renderers it routes to are named for a different mesh.")
    return result


def contexts(reader, chosen, meshes):
    """{controller key: draws props} for the renderers that route to ``meshes``.

    ``meshes`` holds (mesh, source identity) pairs. At most ``MAX_CONTEXT_READS`` routed renderer
    rows are read; a read without an ``animator`` whose controller ``path_id`` is non-zero is
    ignored. The key is (controller CAB casefold, path_id), and a context draws props when any
    renderer read under it reports ``visible is True``.
    """
    rows = {}
    for mesh, source in meshes:
        for row in reader.routed(chosen, mesh, source):
            rows.setdefault(unity_index.identity(row), row)
    result = {}
    for row in list(rows.values())[:MAX_CONTEXT_READS]:
        value = reader.renderer(row) or {}
        animator = value.get("animator")
        controller = animator.get("controller") if isinstance(animator, dict) else None
        if (not isinstance(controller, dict) or not isinstance(controller.get("cab"), str)
                or type(controller.get("path_id")) is not int or controller["path_id"] == 0):
            continue
        key = (controller["cab"].casefold(), controller["path_id"])
        result[key] = result.get(key, False) or value.get("visible") is True
    return result


def _context(reader, row):
    """A routed renderer's prefab identity: its Animator's name and controller."""
    animator = (reader.renderer(row) or {}).get("animator")
    controller = animator.get("controller") if isinstance(animator, dict) else None
    if not isinstance(animator, dict) or not isinstance(controller, dict) or not isinstance(controller.get("cab"), str):
        return None
    return animator.get("name"), controller["cab"].casefold(), controller.get("path_id")


def _materials(reader, chosen, mesh, source, skip=frozenset()):
    """Per routed renderer, the (locator, description) of each of ``mesh``'s section materials.

    Renderers of a ``skip`` prefab context are ignored before the renderer limit applies."""
    sections = len(mesh.get("sections") or [])
    result = []
    rows = [row for row in reader.routed(chosen, mesh, source) if not skip or _context(reader, row) not in skip]
    for row in rows[:MAX_RENDERERS]:
        entries = (reader.renderer(row) or {}).get("materials")
        if not isinstance(entries, list) or len(entries) < sections or not all(isinstance(entry, dict) for entry in entries):
            continue
        described = [reader.material(row, entry) for entry in entries[:sections]]
        if all(value is not None for _locator, value in described):
            result.append(described)
    return result


def _captured_payloads(asset, part):
    """Top-mip bytes digest -> viewer role for one captured part's DDS textures."""
    try:
        data = json.loads((asset / part["metadata_file"]).read_text(encoding="utf-8-sig"))
        component = entries(data)[part["metadata_entry"]]
        groups = component.get("texture_hashes", component.get("textureHashes")) or []
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return {}
    folder = (asset / part["metadata_file"]).parent
    result = {}
    for group in groups if isinstance(groups, list) else []:
        for item in group if isinstance(group, list) else []:
            role = row_role(item)
            if role not in CAPTURED_ROLES or len(item) < 4 or item[1] != ".dds" or not isinstance(item[3], str):
                continue
            try:
                raw = (folder / Path(str(item[3])).name).read_bytes()
            except OSError:
                continue
            payload = unity_dds.top_mip(raw)
            if payload is not None:
                result[hashlib.sha256(payload).hexdigest()] = role
    return result


def _proven_parts(chosen, captured, asset, payloads):
    """(captured texture roles, native mesh, source identity) per matched body part with captured textures."""
    for number, palette in sorted(chosen["matched"].items()):
        proven = {} if "attachment" in palette else payloads(asset, captured[number])
        if proven:
            native = chosen["native"][number][0]
            yield proven, native["mesh"], unity_index.identity(native["row"])


def _learn_slots(reader, chosen, captured, asset, payloads=_captured_payloads):
    """Material slot -> viewer role, proven byte-exactly on captured body parts."""
    votes = {}
    for proven, mesh, source in _proven_parts(chosen, captured, asset, payloads):
        for locator, material in (item for described in _materials(reader, chosen, mesh, source) for item in described):
            for slot in material["textures"]:
                texture = reader.texture(locator, slot.get("texture")) if isinstance(slot, dict) else None
                role = proven.get(hashlib.sha256(texture["data"]).hexdigest()) if texture else None
                if role and isinstance(slot.get("name"), str):
                    votes.setdefault(slot["name"], set()).add(role)
    slots = {slot: next(iter(roles)) for slot, roles in votes.items() if len(roles) == 1}
    # A role fed by two different slots stays unproven.
    claimed = list(slots.values())
    return {slot: role for slot, role in slots.items() if claimed.count(role) == 1}


def _other_outfits(reader, chosen, captured, asset, slots, payloads=_captured_payloads):
    """Prefab contexts whose body renderers mostly wear no captured texture of some learned role.

    One prefab (a transformed form, a skin variant) may re-skin the shared meshes. A context is
    another outfit's when, for a role, fewer than half of the slot textures its proven body parts'
    renderers read are captured textures of that role; a prop it also draws is not the captured
    outfit's. A renderer may be another mesh sharing the bone paths (or a re-skinned part may share
    one texture), so a minority of misses or hits decides nothing.
    """
    seen, worn = Counter(), Counter()
    for proven, mesh, source in _proven_parts(chosen, captured, asset, payloads):
        for row in reader.routed(chosen, mesh, source):
            context = _context(reader, row)
            if context is None:
                continue
            entries = ((reader.renderer(row) or {}).get("materials") or [])[:len(mesh.get("sections") or [])]
            for locator, material in (reader.material(row, entry) for entry in entries if isinstance(entry, dict)):
                for slot in (material or {}).get("textures") or []:
                    role = slots.get(slot.get("name")) if isinstance(slot, dict) else None
                    texture = reader.texture(locator, slot.get("texture")) if role else None
                    if texture:
                        seen[context, role] += 1
                        worn[context, role] += proven.get(hashlib.sha256(texture["data"]).hexdigest()) == role
    return frozenset(context for (context, role), count in seen.items() if 2 * worn[context, role] < count)


def _prop_textures(reader, chosen, mesh, source, slots, library, section, skip=frozenset()):
    """Write the prop's learned-role textures as DDS files; returns ({role: entry}, reason).

    A prop split from one ``section`` of a multi-material mesh uses that section's material.
    """
    if not slots:
        return {}, "No material slot could be proven against the captured textures."
    # The viewer draws a prop with one material; an unsplit multi-material mesh has several.
    if section is None and len(mesh.get("sections") or []) != 1:
        return {}, "The prop uses several materials."
    materials = [described[section or 0] for described in _materials(reader, chosen, mesh, source, skip)]
    if not materials:
        return {}, "No renderer material could be proven for the prop."
    result = {}
    for slot, role in sorted(slots.items()):
        # A renderer whose material has no such slot (an effect variant with other shader inputs) decides
        # nothing; every renderer that has it must give one readable texture.
        textures = []
        for locator, material in materials:
            entry = next((item for item in material["textures"] if isinstance(item, dict) and item.get("name") == slot), None)
            if entry:
                textures.append(reader.texture(locator, entry.get("texture")))
        if any(texture is None for texture in textures) or len({
                (texture["format"], texture["width"], texture["height"], texture["data"]) for texture in textures}) != 1:
            continue
        texture = textures[0]
        try:
            data = unity_dds.encode(texture["width"], texture["height"], texture["format"], texture["data"],
                                    srgb=role == "diffuse")
        except ValueError:
            continue
        digest = hashlib.sha256(data).hexdigest()
        file = f"Props/{digest[:32]}.dds"
        (library / file).write_bytes(data)
        result[role] = dict(file=file, sha256=digest)
    return result, None if result else "The prop materials have no proven textures."


def attach(entries, meshes, client, chosen, index, library, cancel, captured, asset, *, route=None,
           payloads=_captured_payloads, reader=None):
    """Give each written prop entry its proven ``textures``, or a ``texture_error`` saying why not.

    ``payloads(asset, part)`` maps a captured part's texture digests to viewer roles; ``reader``
    may share an extraction's routed renderers and reads.
    """
    reader = reader or Reader(client, index, cancel, route)
    try:
        slots = _learn_slots(reader, chosen, captured, asset, payloads)
    except ValueError as error:
        slots, failure = None, str(error)
    skip = frozenset()
    if slots:
        try:
            skip = _other_outfits(reader, chosen, captured, asset, slots, payloads)
        except ValueError as error:
            slots, failure = None, str(error)
    for entry, mesh in zip(entries, meshes):
        try:
            textures, reason = (_prop_textures(reader, chosen, mesh, entry["source"], slots, library, entry.get("section"), skip)
                                if slots is not None else ({}, failure))
        except ValueError as error:
            textures, reason = {}, str(error)
        if textures:
            entry["textures"] = textures
        else:
            entry["texture_error"] = reason
