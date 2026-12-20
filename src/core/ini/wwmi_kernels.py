"""Recognize the index arithmetic of local WWMI compute shaders without running HLSL."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Projection:
    stride: int
    identity: frozenset = frozenset()
    skipped: frozenset = frozenset()


def _compact(text):
    return re.sub(r"\s+", "", text)


_POSE_SLOTS = {"t37": ("Buffer<uint>", "ForwardMap"), "t38": ("Buffer<float4>", "MergedSkeleton"),
               "u5": ("RWBuffer<float4>", "RemappedSkeleton")}
_BLEND_SLOTS = {"t34": ("Buffer<uint>", "ReverseMap"), "t35": ("Buffer<uint>", "FullRangeVGBuffer"),
                "u4": ("RWBuffer<uint>", "RemappedBlendBuffer")}


def _rename(code, names):
    return re.sub(r"\b\w+\b", lambda m: names.get(m[0], m[0]), code)


def _bindings(code, slots):
    """Identify the inputs by register and type, independently of exporter names."""
    names = {}
    for slot, (kind, role) in slots.items():
        binding = rf":\s*register\s*\(\s*{slot}\s*\)\s*;"
        match = re.search(r"\b(\w+\s*<\s*\w+\s*>)\s+(\w+)\s*" + binding, code)
        if (not match or _compact(match[1]) != kind or match[2] in names
                or len(re.findall(binding, code)) != 1):
            return None
        names[match[2]] = role
        code = code[:match.start()] + code[match.end():]
    return _rename(code, names)


def _indices(code, blend):
    """Bind the local index variables by their definitions before matching uses."""
    names = {}
    index = "vertex_id" if blend else "vg_id"
    patterns = [("ThreadId", r"uint3\s+(\w+)\s*:\s*SV_DispatchThreadID"),
                (index, r"int\s+(\w+)\s*=\s*ThreadId\s*\.\s*x\s*;"),
                ("map_offset", r"int\s+(\w+)\s*=\s*IniParams\s*\[2\]\.x\s*\*")]
    if blend:
        patterns.extend([("remapped_data_offset", r"int\s+(\w+)\s*=\s*vertex_id\s*\*[^;]+\*\s*2\s*;"),
                         ("vg_data_offset", r"int\s+(\w+)\s*=\s*vertex_id\s*\*[^;*]+;"),
                         ("i", r"for\s*\(\s*int\s+(\w+)\s*=")])
    else:
        patterns.extend([("vg_offset", r"int\s+(\w+)\s*=\s*vg_id\s*\*\s*3\s*;"),
                         ("remapped_vg_id", r"int\s+(\w+)\s*=\s*ForwardMap\s*\[")])
    for role, pattern in patterns:
        matches = re.findall(pattern, code)
        if len(matches) != 1 or matches[0] in names:
            return None
        names[matches[0]] = role
        code = _rename(code, {matches[0]: role})
    return _compact(code)


def _program(code, blend):
    # Only literal table sizes and simple IniParams aliases are supported.
    # Do not silently discard includes, conditional alternatives or macro code.
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", code, flags=re.S)
    code = _bindings(code, dict(_BLEND_SLOTS if blend else _POSE_SLOTS, t120=("Texture1D<float4>", "IniParams")))
    if not code:
        return None
    definitions = {}
    body = []
    for line in code.lstrip("\ufeff").splitlines():
        line = line.strip()
        if re.match(r"#define\s", line):
            parts = line.split(None, 2)
            if len(parts) != 3 or parts[1] in definitions:
                return None
            value = _compact(parts[2])
            if not re.fullmatch(r"IniParams\[\d+\]\.[xyzw]|512|1024|\(IniParams\[2\]\.y>0\?IniParams\[2\]\.y:4\)", value):
                return None
            definitions[parts[1]] = value
        elif line in ("#ifdef COMPUTE_SHADER", "#endif"):
            continue
        elif line.startswith("#"):
            return None
        else:
            body.append(line)
    code = "\n".join(body)
    if "#" in code or "\\" in code or re.search(r"\b(?:(?:in)?out|discard)\b", code):
        return None
    code = _indices(_rename(code, definitions), blend)
    if not code:
        return None
    helpers, marker, main = code.partition("[numthreads(64,1,1)]voidmain(uint3ThreadId:SV_DispatchThreadID){")
    if marker and main.endswith("}") and "voidmain(" not in main:
        return helpers, main[:-1]
    return None


def _blocks(text):
    """Split top-level statements and braced branches, rejecting unmatched braces."""
    start = depth = 0
    for index, char in enumerate(text):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                yield ""
                return
        if not depth and char in ";}":
            yield text[start:index + 1]
            start = index + 1
    if start != len(text):
        yield ""


def _rows(dst, src, variables=None):
    offsets = ("", "+1", "+2")
    values = [f"MergedSkeleton[{src}{off}]" for off in offsets]
    if variables:
        return list(zip(variables, values))
    return "".join(f"RemappedSkeleton[{dst}{off}]={value};" for off, value in zip(offsets, values))


def _adjusted_rows(text, dst, src):
    """Permit additive matrix adjustments only around three matching row loads/stores."""
    variables = re.findall(r"(?:float4|,)(\w+)=MergedSkeleton\[" + src + r"(?:\+[12])?\];?", text)
    if len(set(variables)) != 3 or len(variables) != 3:
        return False
    stores = []
    for off, (var, value) in zip(("", "+1", "+2"), _rows(dst, src, variables)):
        if text.count(f"{var}={value}") != 1 or len(re.findall(rf"(?:float4|[^\w]){var}=(?!=)", text)) != 1:
            return False
        store = rf"RemappedSkeleton\[{dst}{re.escape(off)}\]={var}(?:[+-][^;{{}}]+)?;"
        stores.append(store)
    # A branch may adjust all three rows, but cannot return after a partial write.
    return text.count("RemappedSkeleton") == 3 and bool(re.search(
        "".join(stores) + r"(?:return;)?\}+$", text))


def _pose(helpers, main):
    prefix = "intvg_id=ThreadId.x;if(vg_id>=IniParams[1].w){return;}intvg_offset=vg_id*3;"
    end = _rows("vg_offset", "remapped_vg_id")
    if not main.startswith(prefix) or not main.endswith(end):
        return None
    before, marker, after = main[len(prefix):-len(end)].partition(
        "intremapped_vg_id=ForwardMap[map_offset+vg_id]*3;")
    stride = re.search(r"intmap_offset=IniParams\[2\]\.x\*(512|1024);$", before)
    if not marker or not stride or "ForwardMap" in helpers + before + after:
        return None
    identity, skipped, writers = set(), set(), set()
    for block in _blocks(before[:stride.start()]):
        if re.fullmatch(r"int\w+=IniParams\[\d+\]\.[xyzw]>0\?\d+:\d+;", block):
            continue
        branch = re.fullmatch(r"if\(IniParams\[2\]\.x==(\d{1,4})\)\{([^{}]*)return;\}", block)
        if not branch or int(branch[1]) in identity | skipped:
            return None
        row, body = int(branch[1]), branch[2]
        if body == _rows("vg_offset", "vg_offset"):
            identity.add(row)
            continue
        call = re.fullmatch(r"(\w+)\(vg_id,vg_offset,[^;]+\);", body)
        if not call:
            if "RemappedSkeleton" in body:
                return None
            skipped.add(row)
            continue
        header = re.search(rf"void{call[1]}\(int\w+,int(\w+),float\w+\)\{{", helpers)
        if not header or helpers.count(call[1] + "(") != 1:
            return None
        writers.add(call[1])
        function = next(_blocks(helpers[header.end() - 1:]), "")
        offset = header[1]
        if ("return" in function or function.count(offset) != 6
                or not _adjusted_rows(function, offset, offset)):
            return None
        identity.add(row)
    if helpers.count("RemappedSkeleton") != 3 * len(writers):
        return None
    if after:
        if (not after.startswith("if(") or not after.rstrip("}").endswith("return;")
                or after.count("return") != 1 or after.count("vg_offset") != 3
                or after.count("remapped_vg_id") != 3
                or not _adjusted_rows(after, "vg_offset", "remapped_vg_id")):
            return None
    return Projection(int(stride[1]), frozenset(identity), frozenset(skipped))


def recognize_kernel(code, *, blend):
    program = _program(code, blend)
    if not program:
        return None
    helpers, main = program
    if not blend:
        return _pose(helpers, main)
    weights = "(IniParams[2].y>0?IniParams[2].y:4)"
    template = ("intvertex_id=ThreadId.x;if(vertex_id>=IniParams[0].y){return;}"
                "intmap_offset=IniParams[2].x*STRIDE;"
                f"intremapped_data_offset=vertex_id*{weights}*2;intvg_data_offset=vertex_id*{weights};"
                f"for(inti=0;i<{weights};i++){{"
                "RemappedBlendBuffer[remapped_data_offset+i]=ReverseMap[map_offset+FullRangeVGBuffer[vg_data_offset+i]];}")
    for stride in (512, 1024):
        if not helpers and main == template.replace("STRIDE", str(stride)):
            return Projection(stride)
    return None


def _direct_main(code, slots):
    code = re.sub(r"//[^\n]*|/\*.*?\*/", " ", code, flags=re.S)
    if "#" in code or "\\" in code or re.search(r"\b(?:in)?out\b", code):
        return None
    code = _bindings(code, slots)
    if not code:
        return None
    entry = re.search(r"\[\s*numthreads\s*\(\s*64\s*,\s*1\s*,\s*1\s*\)\s*\]\s*"
                      r"void\s+main\s*\(\s*uint3\s+(\w+)\s*:\s*SV_DispatchThreadID\s*\)\s*\{", code)
    if not entry or not code.rstrip().endswith("}"):
        return None
    helpers = _compact(code[:entry.start()])
    main = _rename(code[entry.end():].rstrip()[:-1], {entry[1]: "thread"})
    return helpers, main


def direct_merge(code):
    """Verify the three rows copied from a native constant buffer into merged space."""
    program = _direct_main(code, {"t120": ("Texture1D<float4>", "params"), "u6": ("RWBuffer<float4>", "target")})
    if not program:
        return False
    helpers, body = program
    cb = re.fullmatch(r"cbuffer\w+:register\(b8\)\{float4(\w+)\[768\];\};?", helpers)
    match = re.fullmatch(
        r"if\(thread\.x>=\(uint\)params\[1\]\.w\)(?:return;|\{return;\})"
        r"uint(\w+)=thread\.x\*3;uint(\w+)=\(\(uint\)params\[1\]\.z\+thread\.x\)\*3;(.+)", _compact(body))
    if not cb or not match or match[1] == match[2]:
        return False
    return match[3] == "".join(f"target[{match[2]}{off}]={cb[1]}[{match[1]}{off}];"
                               for off in ("", "+1", "+2"))


def direct_gather(code):
    """A single compact map, optionally followed by local rigid pose adjustments."""
    program = _direct_main(code, _POSE_SLOTS)
    if not program:
        return False
    helpers, body = program
    if "RemappedSkeleton" in helpers or "ForwardMap" in helpers:
        return False
    main = _compact(body)
    index = "thread.x"
    local = re.match(r"uint(\w+)=thread\.x;", main)
    if local:
        index = local[1]
        main = main[local.end():]
    main = re.sub(rf"^if\({re.escape(index)}>=256\)(?:return;|\{{return;\}})", "", main)
    offsets = re.match(rf"uint(\w+)={re.escape(index)}\*3;uint(\w+)=ForwardMap\[{re.escape(index)}\]\*3;", main)
    if not offsets or len({index, offsets[1], offsets[2]}) != 3:
        return False
    dst, src = offsets.groups()
    rows = _rows(dst, src)
    rest = main[offsets.end():]
    if rest == rows:
        return True
    # Procedural transforms may replace a finite list of slots. Use the authored
    # per-slot map for clip playback, never evaluate the adjustment shader.
    branch = re.match(rf"if\(({re.escape(index)}!=\d+(?:&&{re.escape(index)}!=\d+)*)\)\{{"
                      + re.escape(rows) + r"return;\}", rest)
    if not branch:
        return False
    tail = rest[branch.end():]
    stores = "".join(rf"RemappedSkeleton\[{dst}{off}\]=float4\((\w+)\[{i}\],(\w+)\.{axis}\);"
                     for i, (off, axis) in enumerate(zip(("", r"\+1", r"\+2"), "xyz")))
    match = re.search(stores + "$", tail)
    if not match or match.groups() != match.groups()[:2] * 3:
        return False
    motion = tail[:match.start()]
    return ("return" not in motion and "RemappedSkeleton" not in motion and "MergedSkeleton" not in motion
            and dst not in motion and "float3x3" + match[1] + "=" in motion
            and "float3" + match[2] + "=" in motion and "ForwardMap[" in motion)
