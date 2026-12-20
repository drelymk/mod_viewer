"""WWMI native CB merging and direct compact palette publication."""

import re
import struct

import pytest

from core.geometry.skinning import decode_skinning
from core.ini.draw_groups import build_draw_groups
from core.ini.sections import extract_resources, parse_sections
from tests.support.wwmi_skeleton import modern_merged_skeleton_ini


_MERGE = """
cbuffer Pose : register(b8) { float4 rows[768]; };
Texture1D<float4> config : register(t120);
RWBuffer<float4> combined : register(u6);
[numthreads(64,1,1)]
void main(uint3 work : SV_DispatchThreadID) {
    if (work.x >= (uint)config[1].w) return;
    uint first = work.x * 3;
    uint last = ((uint)config[1].z + work.x) * 3;
    combined[last] = rows[first];
    combined[last+1] = rows[first+1];
    combined[last+2] = rows[first+2];
}
"""

_GATHER = """
Buffer<uint> indices : register(t37);
Buffer<float4> combined : register(t38);
RWBuffer<float4> compact : register(u5);
[numthreads(64,1,1)]
void main(uint3 work : SV_DispatchThreadID) {
    uint localRow = work.x * 3;
    uint fullRow = indices[work.x] * 3;
    compact[localRow] = combined[fullRow];
    compact[localRow+1] = combined[fullRow+1];
    compact[localRow+2] = combined[fullRow+2];
}
"""


def _program():
    text = modern_merged_skeleton_ini()
    text = re.sub(r"(?ms)^\[CommandListCollect\].*?(?=^\[)", lambda _: r"""[CommandListCollect]
if $merge == 0 && vs-cb4 == 1234.5
cs-cb8 = ref vs-cb4
cs-u6 = ResourcePoseARW
run = CustomShaderJoin
$merge = 1
endif
if $merge == 1 && vs-cb4 == 1234.5 && vs-cb3 == 1234.5
cs-cb8 = ref vs-cb3
cs-u6 = ResourcePoseBRW
run = CustomShaderJoin
$merge = 2
endif
[CustomShaderJoin]
cs = join.hlsl
z1 = $\WWMIv1\vg_offset
w1 = $\WWMIv1\vg_count
dispatch = $\WWMIv1\vg_count/64+1, 1, 1
cs-u6 = null
[CustomShaderProject]
cs = project.hlsl
dispatch = 4, 1, 1
cs-u5 = null
""", text)
    text = text.replace("ResourcePoseB = copy ResourcePoseBRW\n", """ResourcePoseB = copy ResourcePoseBRW
cs-t37 = ResourceTable
cs-t38 = ResourcePoseA
cs-u5 = ResourceScratchA
run = CustomShaderProject
ResourceCurrent = copy ResourceScratchA
cs-t37 = ResourceTable
cs-t38 = ResourcePoseB
cs-u5 = ResourceScratchB
run = CustomShaderProject
ResourcePrevious = copy ResourceScratchB
[ResourceTable]
type = Buffer
format = R16_UINT
filename = map.buf
[ResourceScratchA]
type = Buffer
format = R32G32B32A32_FLOAT
array = 768
[ResourceScratchB]
type = Buffer
format = R32G32B32A32_FLOAT
array = 768
[ResourceCurrent]
[ResourcePrevious]
[ResourceAltPoints]
format = R32G32B32_FLOAT
stride = 12
filename = other.pos
[ResourceAltJoints]
type = Buffer
format = R8_UINT
stride = 8
filename = other.blend
""")
    text = re.sub(r"(?ms)^run = CommandListChecks.*?^run = CommandListCleanup", "post run = CommandListBind", text)
    return re.sub(r"(?ms)^vb4 = ResourceJoints.*?(?=^\[)", """ResourceSavedBlend = ref vb4
vb4 = ResourceJoints
if $mode == 1 || $mode == 2
vb0 = ResourceAltPoints
vb4 = ResourceAltJoints
endif
vs-cb4 = ResourceCurrent
if vs-cb3 == 1234.5
vs-cb3 = ResourcePrevious
endif
drawindexed = 3, 0, 0
vb4 = ref ResourceSavedBlend
""", text)


def _draws(tmp_path, text, merge=_MERGE, gather=_GATHER):
    from core.mod_source import DirectoryModSource

    (tmp_path / "join.hlsl").write_text(merge)
    (tmp_path / "project.hlsl").write_text(gather)
    sections = parse_sections(str(tmp_path / "mesh.ini"), text=text)
    groups = build_draw_groups(sections, extract_resources(sections), gating_vars={"mode"},
                               resource_source=DirectoryModSource(str(tmp_path)))
    return [draw for group in groups for draw in group["draws"]]


def test_post_draw_tracks_the_pose_pair_and_switched_geometry(tmp_path):
    draws = _draws(tmp_path, _program())
    assert {(d.position_file, d.skinning_source.file) for d in draws} == {
        ("mesh.pos", "mesh.blend"), ("other.pos", "other.blend")}
    for draw in draws:
        source = draw.skinning_source
        assert source.require_merged_layout and source.forward_palette.file == "map.buf"
        data = decode_skinning(source, bytes([0, 1, 0, 0, 128, 127, 0, 0]), [0],
                               forward_map_data=struct.pack("<256H", 2, 0, *([0] * 254)))
        assert data.bone_ids == (0, 2)


@pytest.mark.parametrize("before,after", [
    ("config[1].z", "config[1].y"),
    ("indices[work.x]", "indices[work.x+1]"),
    ("cs-t38 = ResourcePoseB", "cs-t38 = ResourcePoseA"),
    ("vs-cb3 = ResourcePrevious", "vs-cb3 = ResourceCurrent"),
    ("drawindexed = 3", "vs-cb4 = copy ResourceCurrent\ndrawindexed = 3"),
    ("drawindexed = 3", "vs-cb4 = null\ndrawindexed = 3"),
    ("cs-u5 = ResourceScratchA", "cs-u5 = ResourceScratchB"),
    ("run = CommandListPublish", "run = CommandListPublish\nResourceCurrent = null"),
])
def test_direct_gather_rejects_unverified_inputs(tmp_path, before, after):
    text = _program()
    assert before in text + _MERGE + _GATHER
    draws = _draws(tmp_path, *(item.replace(before, after) for item in (text, _MERGE, _GATHER)))
    assert draws and not any(d.skinning_source and d.skinning_source.require_merged_layout for d in draws)


def test_gather_keeps_the_base_map_for_procedural_rigid_transforms(tmp_path):
    shader = _GATHER.replace("uint localRow", "uint slot = work.x; if (slot >= 256) return; uint localRow")
    shader = shader.replace("work.x * 3", "slot * 3").replace("indices[work.x]", "indices[slot]")
    shader = shader.replace("compact[localRow] =", "if (slot != 3 && slot != 5) { compact[localRow] =")
    shader = shader.rstrip()[:-1] + """
        return;
    }
    uint anchor = indices[2];
    float3x3 rotation = float3x3(1,0,0,0,1,0,0,0,1);
    float3 translation = float3(anchor,0,0);
    compact[localRow] = float4(rotation[0], translation.x);
    compact[localRow+1] = float4(rotation[1], translation.y);
    compact[localRow+2] = float4(rotation[2], translation.z);
}
"""
    draws = _draws(tmp_path, _program(), gather=shader)
    assert draws and all(d.skinning_source.forward_palette for d in draws)
    changed = shader.replace("rotation[1]", "rotation[2]")
    assert not any(d.skinning_source and d.skinning_source.forward_palette
                   for d in _draws(tmp_path, _program(), gather=changed))
