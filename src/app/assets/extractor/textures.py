from collections import defaultdict
import hashlib
import re
from .image_headers import image_metadata
from .capture import FILE


def _auxiliary(texture):
    return texture["format"] in ("R16_UNORM", "R16_FLOAT", "R16_TYPELESS", "R10G10B10A2_UNORM") or (
        texture.get("width", 0) <= 4 and texture.get("height", 0) <= 4 and texture.get("width", 0) > 0)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while data := f.read(1024 * 1024):
            h.update(data)
    return h.hexdigest()


def _image_record(inv, name):
    path = inv.path(name)
    stat = path.stat()
    key = ((stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
           if getattr(stat, "st_ino", 0) else str(path))
    cache = getattr(inv, "_texture_records", None)
    if cache is None:
        cache = inv._texture_records = {}
    if key not in cache:
        cache[key] = dict(sha256=digest(path), **image_metadata(path))
    return cache[key]


def _captured_roles(inv, draw, images, color):
    family = inv.family
    if family is None or (not family.roles_without_color_target and not color):
        return {}, 0
    by_slot = defaultdict(list)
    for slot, h, ext, name in images:
        by_slot[slot].append((ext != ".dds", ext != ".png", h, name))
    textures = []
    for slot, variants in by_slot.items():
        _, _, h, name = min(variants)
        resource = draw.bindings["ps-t"].get(slot)
        textures.append(dict(slot=slot, hash=h, resource=vars(resource) if resource else {},
                             format=inv.formats.get(name, "unknown"), contaminated="!" in name,
                             **_image_record(inv, name)))
    return family.material_evidence(textures, color, draw.shaders.get("ps", ""))


def _texture(inv, draw, slot, identity, name):
    record = dict(role=f"TextureSlot{slot:02d}", slot=slot, hash=identity, file=name,
                  format=inv.formats.get(name, "unknown"), draw=draw.id,
                  shader=draw.shaders.get("ps", ""), vertex_shader=draw.shaders.get("vs", ""),
                  resource=vars(draw.bindings["ps-t"][slot]) if slot in draw.bindings["ps-t"] else None,
                  contaminated="!" in name, role_confidence="unknown", **_image_record(inv, name))
    if identity and (entry := FILE.match(name)) and not entry[3]:
        record["hash_source"] = "logged_dedup"
    record["binding_verified"] = bool(identity and not record["contaminated"]
                                      and (record["resource"] or {}).get("hash") == identity)
    return record


def collect(inv, draws, context):
    """Keep the chosen pass's textures independently of role inference and report all passes."""
    candidates = []
    for draw in draws:
        images = []
        entries = inv.entries.get(draw.id, {})
        for (slot, h, ext), names in entries.items():
            if not slot.startswith("ps-t") or ext not in (".dds", ".jpg", ".jpeg", ".png"):
                continue
            for name in names:
                try:
                    inv.path(name)
                except FileNotFoundError:
                    continue
                identity = h
                if not identity:
                    # Replacement snapshots may omit their hash in the draw filename.
                    # Only the exact logged payload alias supplies that missing identity;
                    # an earlier slot binding can still describe the replaced resource.
                    target = inv.targets.get(name, "")
                    match = re.fullmatch(r"deduped/([a-f0-9]{8})-[^/\\.]+" + re.escape(ext),
                                         target, re.IGNORECASE)
                    if match:
                        identity = match[1].lower()
                images.append((int(slot[4:]), identity, ext, name))
        color = any(slot == "o0" for slot, _hash, _ext in entries)
        if images:
            candidates.append((color, draw, images))
    if not candidates:
        return []
    # Stable first material draw wins ties, rather than an early shadow pass.
    captured_roles = {draw.id: _captured_roles(inv, draw, images, color)
                  for color, draw, images in candidates}
    color, draw, images = max(candidates, key=lambda x: (x[0], bool(captured_roles[x[1].id][0]), captured_roles[x[1].id][1], -x[1].sequence))
    by_slot = defaultdict(list)
    for slot, h, ext, name in images:
        by_slot[slot].append((ext != ".dds", ext != ".png", h, name))
    result = []
    for slot, variants in sorted(by_slot.items()):
        _, _, h, name = min(variants)
        context.tick("Collecting material textures")
        result.append(_texture(inv, draw, slot, h, name))
    roles = captured_roles[draw.id][0]
    family = inv.family
    pass_kind = family.pass_kind(roles) if family else "unknown"
    for t in result:
        t["pass_kind"] = pass_kind
        if t["slot"] in roles:
            t["role"] = roles[t["slot"]]
            t["role_confidence"] = f"inferred_{inv.capture_family}_pass_format_bindings"
            if family.captured_role_note and (note := family.captured_role_note(captured_roles[draw.id][1])):
                t["role_note"] = note
        t["auxiliary"] = t["slot"] not in roles and _auxiliary(t)
        if family and family.texture_override and (update := family.texture_override(t, roles)):
            t.update(update)
    # Inference changes automatic roles, never captured-pass membership.
    from .pixel_roles import apply_fallback
    apply_fallback(inv, result, color, context)
    for texture in result:
        texture["captured_pass"] = True
    preferred = {t["slot"]: t for t in result}
    alternates = defaultdict(int)
    for candidate_color, candidate, images in candidates:
        variants = defaultdict(list)
        for slot, h, ext, name in images:
            variants[slot, h].append((ext != ".dds", ext != ".png", name))
        for (slot, h), names in sorted(variants.items()):
            _, _, name = min(names)
            if candidate.id == draw.id and any(t["file"] == name for t in result):
                continue
            main = preferred.get(slot)
            alternates[slot] += 1
            alternate = _texture(inv, candidate, slot, h, name)
            dynamic = (main and h == main["hash"] and alternate["sha256"] != main["sha256"]
                       and candidate_color == color and candidate.shaders.get("ps", "") == draw.shaders.get("ps", ""))
            alternate.update(role=f"TextureSlot{slot:02d}Variant{alternates[slot]:03d}",
                             role_confidence="dynamic_alternate" if dynamic else "captured_other_pass",
                             auxiliary=True, captured_pass=candidate.id == draw.id,
                             role_note="Captured binding retains its source pass; automatic roles keep the preferred snapshot.")
            result.append(alternate)
    return result
