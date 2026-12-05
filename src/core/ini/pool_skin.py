"""Prove a compute-skinned vertex pool that serves a static exported mesh.

Some merged-skeleton mods skin an exported component on the GPU every frame:
a custom shader reads the mod's exported Position and Blend files plus a bone
palette built at runtime, writes the result into an ``RWByteAddressBuffer`` pool
resource, and the component's draws bind that pool as ``vb0``. The pool has no
file, so without a proof such a draw has no geometry source.

This is a bounded template proof. The skinning shader must be the exact
reference kernel (``pool_skin_kernels``), bound once as ``cs-u0`` output with
file-backed ``cs-t1`` Position and ``cs-t2`` Blend inputs, and nothing else may
write the pool. The pool then stands for its Position file at rest.

The Blend IDs of such a mod index a merged bone pool. When the whole chain is
the reference kernels (import into a store slot, gather into the pool, palette
from the pool, skin) the pool's segments are read from the static component
table, each tied to the native Blend hash whose Blend pass imports it. That
layout lets the viewer map every ID to its captured native bone; the runtime
palette itself is never evaluated and no pose is inferred.
"""

from dataclasses import dataclass
import re

from ..geometry.buffers import _res_get
from .animation_resources import _strip_hlsl_comments
from .command_phases import parse_command_line
from .pool_skin_kernels import (
    CLEAR_TEMPLATE, GATHER_TEMPLATE, IMPORT_TEMPLATE, PALETTE_TEMPLATE, SKINNING_TEMPLATE,
)
from .skeleton_programs import _commands

POOL_VERTEX_STRIDE = 40
# Skin parameters (vertex count, Blend stride, weight offset | format << 16, ID offset) of the
# 32-byte layout: four Float32 weights, then four UInt32 bone IDs.
_BLEND_32_PARAMS = (32, 1 << 16, 16)
_MAX_FLATTENED = 4096

_POOL_BINDING = re.compile(r"(?P<name>[\w.\-\\]+?)(?:\[[^\]]*\])?")
_READ_KEYS = re.compile(r"(?:\w+-t\d+|vb\d+|ib)")


@dataclass(frozen=True, slots=True)
class PoolSkinProof:
    """Static files a proven pool stands for, and the merged palette layout when proven."""

    position_file: str
    blend_file: str
    stride: int = POOL_VERTEX_STRIDE
    # ``(native Blend hash, first pool bone, bone count)``; empty when the palette is unproven.
    layout: tuple = ()


def _compact(text):
    return re.sub(r"\s+", "", _strip_hlsl_comments(text or ""))


_KERNELS = {_compact(text): kind for kind, text in (
    ("skin", SKINNING_TEMPLATE), ("import", IMPORT_TEMPLATE), ("gather", GATHER_TEMPLATE),
    ("palette", PALETTE_TEMPLATE), ("clear", CLEAR_TEMPLATE))}


def pool_name(value):
    """Resource of a binding, without its ``[index]`` suffix, case-folded."""
    match = _POOL_BINDING.fullmatch((value or "").removeprefix("ref ").strip())
    return match["name"].casefold() if match else None


def _mentions(name, text):
    return re.search(rf"(?<![\w.\-\\$]){re.escape(name)}(?![\w.\-\\])", text) is not None


def _bindings(rows):
    """``{cs-slot: [(if depth, resource)]}`` of non-null bindings, or None with phased commands."""
    bound, depth = {}, 0
    for phase, text in rows:
        if phase:
            return None
        if text.startswith("if "):
            depth += 1
        elif text == "endif":
            depth -= 1
        elif not text.startswith(("elif ", "else if ")) and text != "else":
            key, sep, value = text.partition(" = ")
            if sep and re.fullmatch(r"cs-[tu]\d+", key):
                value = value.removeprefix("ref ")
                if value != "null":
                    bound.setdefault(key, []).append((depth, value))
    return bound


def _single(bound, key):
    """The one unconditional binding of a slot, or None."""
    items = bound.get(key, [])
    return items[0][1] if len(items) == 1 and not items[0][0] else None


def _kernel_sections(sections, commands, read_shader):
    """``{custom shader section: (kernel kind, bindings)}`` for reference kernels."""
    found = {}
    for section, rows in commands.items():
        if not section.startswith("customshader"):
            continue
        raw = next((lines for key, lines in sections.items() if key.casefold() == section), ())
        paths = []
        for line in raw:
            key, sep, value = parse_command_line(line).text.partition("=")
            if sep and key.strip().casefold() == "cs":
                paths.append(value.strip())
        kind = _KERNELS.get(_compact(read_shader(paths[0]))) if len(paths) == 1 else None
        bound = _bindings(rows) if kind else None
        if bound is not None:
            found[section] = (kind, bound)
    return found


def _dispatched(commands, section):
    return any(text == f"run = {section}" for rows in commands.values() for _phase, text in rows)


def _written_outside(commands, resource, writers):
    """Whether a command other than reads and the UAV binds of ``writers`` names ``resource``."""
    for owner, rows in commands.items():
        for _phase, text in rows:
            if not _mentions(resource, text):
                continue
            key, _sep, value = text.partition(" = ")
            if _READ_KEYS.fullmatch(key):
                continue
            if owner in writers and re.fullmatch(r"cs-u\d+", key) and pool_name(value) == resource:
                continue
            return True
    return False


def _fields(lines):
    """``{key: value}`` of a resource section, keys and values case-folded."""
    fields = {}
    for line in lines:
        key, sep, value = parse_command_line(line).text.casefold().partition("=")
        if sep:
            fields.setdefault(key.strip(), value.strip())
    return fields


def _words(declared, resource):
    """The ``data =`` words of a static ``R32G32B32A32_UINT`` buffer, or None."""
    fields = _fields(declared.get(resource, ()))
    data = fields.get("data", "").replace(",", " ").strip()
    if (fields.get("type") != "buffer" or fields.get("format") != "r32g32b32a32_uint"
            or "filename" in fields or not re.fullmatch(r"\d+(?: \d+)*", data)):
        return None
    words = [int(word) for word in data.split()]
    return words if len(words) % 4 == 0 else None


def pool_skin_outputs(sections, resources, read_shader):
    """Return ``folded pool name -> PoolSkinProof`` for pools written only by the proven kernel.

    ``read_shader(value)`` returns the text of an INI shader reference or None.
    """
    commands = _commands(sections)
    if not commands:
        return {}
    shaders = _kernel_sections(sections, commands, read_shader)
    declared = {key.casefold(): lines for key, lines in sections.items()}
    result = {}
    for section, (kind, bound) in shaders.items():
        if kind != "skin":
            continue
        outputs = bound.get("cs-u0", [])
        pool = pool_name(outputs[0][1]) if len(outputs) == 1 and not outputs[0][0] else None
        inputs = [_single(bound, key) for key in ("cs-t1", "cs-t2")]
        files = [_res_get(resources, name or "").get("filename") for name in inputs]
        if (pool is None or not all(files) or pool in result
                or any(pool_name(value) != pool for _depth, value in bound.get("cs-u1", []))):
            continue
        fields = _fields(declared.get(pool, ()))
        if (fields.get("type") != "rwbyteaddressbuffer" or fields.get("stride") != str(POOL_VERTEX_STRIDE)
                or not _dispatched(commands, section) or _written_outside(commands, pool, {section})
                or any(_written_outside(commands, name, ()) for name in inputs)):
            continue
        layout = _palette_layout(commands, declared, shaders, bound) or ()
        result[pool] = PoolSkinProof(files[0], files[1], layout=layout)
    return result


def _flatten(commands, root):
    """Ordered ``(position, phase, text, if frames)`` of a command list and every list it runs."""
    rows = []

    def walk(section, frames, active):
        if section in active or len(rows) > _MAX_FLATTENED:
            raise RecursionError(section)
        base = len(frames)
        frames = list(frames)
        for index, (phase, text) in enumerate(commands[section]):
            if text.startswith("if "):
                frames.append((text[3:], 0))
            elif text.startswith(("elif ", "else if ")) and len(frames) > base:
                frames[-1] = (text.split(" ", 2 if text.startswith("else if ") else 1)[-1], 1)
            elif text == "else" and len(frames) > base:
                frames[-1] = ("else", 1)
            elif text == "endif" and len(frames) > base:
                frames.pop()
            rows.append(((section, index), phase, text, tuple(frames)))
            target = text.removeprefix("run = ") if text.startswith("run = ") else None
            if target in commands and target.startswith("commandlist") and not phase:
                walk(target, frames, active | {section})

    try:
        walk(root, (), frozenset())
    except RecursionError:
        return None
    return rows


def _blend_pass(frames):
    """Whether an enclosing ``if``/``elif`` branch requires ``DRAW_TYPE == 1`` (a Blend pass)."""
    return any("||" not in condition and "draw_type == 1" in re.split(r"\s*&&\s*", condition)
               for condition, _branch in frames)


def _palette_layout(commands, declared, shaders, skin):
    """``((native Blend hash, first bone, count), ...)`` when the whole palette chain is proven."""
    def writers(kind, resource):
        return [name for name, (found_kind, bound) in shaders.items()
                if found_kind == kind and pool_name(_single(bound, "cs-u0") or "") == resource]

    def slot(section, key):
        return pool_name(_single(shaders[section][1], key) or "") if section else None

    palette_resource = pool_name(_single(skin, "cs-t0") or "")
    palettes = writers("palette", palette_resource) if palette_resource else []
    palette = palettes[0] if len(palettes) == 1 else None
    pool = slot(palette, "cs-t0")
    # Each component has its own gather list; they share the pool, store and component table.
    gathers = writers("gather", pool) if pool else []
    store = slot(gathers[0], "cs-t0") if gathers else None
    importers = writers("import", store) if store else []
    importer = importers[0] if len(importers) == 1 else None
    components = slot(palette, "cs-t1")
    if (not importer or not components or any(slot(name, "cs-t0") != store or slot(name, "cs-t1") != components
                                             for name in gathers) or slot(importer, "cs-t1") != components):
        return None
    clears = {name for name, (kind, _bound) in shaders.items() if kind == "clear" and slot(name, "cs-u0") == store}
    if (not all(_dispatched(commands, name) for name in (palette, importer, *gathers))
            or _written_outside(commands, palette_resource, {palette})
            or _written_outside(commands, pool, set(gathers))
            or _written_outside(commands, store, {importer, *clears})
            or _written_outside(commands, components, ())):
        return None
    words = _words(declared, components)
    drawn_params = _words(declared, slot(palette, "cs-t2"))
    skin_params = _words(declared, pool_name(_single(skin, "cs-t3") or ""))
    if not words or len(words) % 8 or not drawn_params or len(drawn_params) != 4 or skin_params is None or len(skin_params) != 4:
        return None
    if tuple(skin_params[1:]) != _BLEND_32_PARAMS:
        return None
    entries = [tuple(words[i:i + 4]) for i in range(0, len(words), 8)]
    if any(flag != 1 or parent >= len(entries) for _offset, _count, parent, flag in entries):
        return None
    ordered = sorted((offset, count) for offset, count, _parent, _flag in entries)
    gather_params = [_words(declared, slot(name, "cs-t2")) for name in gathers]
    if (drawn_params[1] != len(entries) or drawn_params[2] < max(offset + count for offset, count in ordered)
            or any(not params or params[1] != len(entries) or params[3] != gather_params[0][3]
                   for params in gather_params)):
        return None
    if any(offset + count > following for (offset, count), (following, _other) in zip(ordered, ordered[1:])):
        return None
    tables = _native_tables(commands, importer, slot(importer, "cs-t0"))
    drawn = drawn_params[0]
    if not tables or drawn not in tables.values() or any(table >= len(entries) for table in tables.values()):
        return None
    return tuple(sorted((native, entries[table][0], entries[table][1]) for native, table in tables.items()))


def _native_tables(commands, importer, input_resource):
    """``{native Blend hash: component table index}`` of the Blend passes that import a component.

    A hashed override's Blend pass (``DRAW_TYPE == 1``) copies the native palette into the import
    input, names the component's table index and runs the list that imports it. Every write of the
    input and of the table variable must belong to such a pass, once each, in that order.
    """
    callers = [name for name, rows in commands.items()
               if name.startswith("commandlist") and any(not phase and text == f"run = {importer}" for phase, text in rows)]
    flat = _flatten(commands, callers[0]) if len(callers) == 1 and input_resource else None
    runs = [i for i, row in enumerate(flat or ()) if row[2] == f"run = {importer}"]
    if len(runs) != 1:
        return None
    table_writes = [row for row in flat[:runs[0]] if row[2].partition(" = ")[0] == "z0"]
    # Earlier helpers (slot claiming) may save and restore the parameters; the import sees the last write.
    last = table_writes[-1] if table_writes else None
    variable = last[2].partition(" = ")[2] if last and not last[1] and last[0][0] == callers[0] else ""
    if not re.fullmatch(r"\$\w+", variable):
        return None
    caller = callers[0]
    keys = (variable, input_resource)
    writes = {(section, index) for section, rows in commands.items() for index, (_phase, text) in enumerate(rows)
              if text.partition(" = ")[0] in keys}
    native, accounted = {}, set()
    for section, rows in commands.items():
        if not section.startswith("textureoverride"):
            continue
        flat = _flatten(commands, section)
        if flat is None:
            return None
        order = {row[0]: index for index, row in enumerate(flat)}
        inputs = [row for row in flat if row[2].partition(" = ")[0] == input_resource]
        tables = [row for row in flat if row[2].partition(" = ")[0] == variable]
        calls = [row for row in flat if row[2] == f"run = {caller}"]
        if not (inputs or tables or calls):
            continue
        hashes = [text[7:] for _phase, text in rows if text.startswith("hash = ")]
        value = tables[0][2].partition(" = ")[2] if len(tables) == 1 else ""
        if (len(hashes) != 1 or not re.fullmatch(r"[0-9a-f]{8}", hashes[0]) or len(inputs) != 1 or len(calls) != 1
                or not re.fullmatch(r"\d+", value) or inputs[0][2].partition(" = ")[2] not in ("ref vs-t0", "vs-t0")
                or any(row[1] for row in (*inputs, *tables, *calls))
                or not all(_blend_pass(row[3]) for row in (*inputs, *tables, *calls))
                or max(order[inputs[0][0]], order[tables[0][0]]) > order[calls[0][0]]
                or native.setdefault(hashes[0], int(value)) != int(value)):
            return None
        accounted.update((inputs[0][0], tables[0][0]))
    if len(set(native.values())) != len(native) or accounted != writes:
        return None
    return native or None
