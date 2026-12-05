"""A compute-skinned vertex pool stands for its static exported vertices."""

import pytest

from core.games.handlers import HANDLER_IDS
from core.ini.draw_groups import build_draw_groups
from core.ini.pool_skin_kernels import (
    CLEAR_TEMPLATE, GATHER_TEMPLATE, IMPORT_TEMPLATE, PALETTE_TEMPLATE, SKINNING_TEMPLATE,
)
from core.ini.sections import extract_resources, parse_sections
from core.mod_source import DirectoryModSource

_INI = """[TextureOverride_VB_aaaa1111_aaaa1111_Blend]
hash = 33333333
handling = skip
if DRAW_TYPE == 2 || DRAW_TYPE == 4
	vb1 = ResourceAaaa1111Texcoord
	vb2 = ResourceAaaa1111Blend
	checktextureoverride = ib
elif DRAW_TYPE == 1
	run = CommandListSkin
endif

[TextureOverride_IB_aaaa1111]
hash = aaaa1111
handling = skip

[TextureOverride_aaaa1111_3_0]
hash = aaaa1111
match_first_index = 0
match_index_count = 3
ib = Resource_aaaa1111_3_0_Index
run = CommandListSkin
ResourceGameVb0 = ref vb0
vb0 = ref PoolOut[$slot]
drawindexed = 3,0,0
vb0 = ref ResourceGameVb0

[CommandListSkin]
run = CustomShaderSkin

[CustomShaderSkin]
cs = shaders/skin.hlsl
cs-t1 = ref ResourceSkinPosition
cs-t2 = ref ResourceSkinBlend
cs-u0 = ref PoolOut[$slot]
if $slot != $previous
	cs-u1 = ref PoolOut[$previous]
else
	cs-u1 = null
endif
dispatch = 1, 1, 1
cs-u0 = null
cs-u1 = null

[PoolOut]
pool_size = 4
type = RWByteAddressBuffer
stride = 40
array = 4
bind_flags = vertex_buffer shader_resource unordered_access

[ResourceSkinPosition]
type = ByteAddressBuffer
filename = meshes/skin-position.buf

[ResourceSkinBlend]
type = ByteAddressBuffer
filename = meshes/skin-blend.buf

[ResourceAaaa1111Texcoord]
stride = 20
filename = meshes/texcoord.buf

[ResourceAaaa1111Blend]
stride = 32
filename = meshes/blend.buf

[Resource_aaaa1111_3_0_Index]
format = DXGI_FORMAT_R32_UINT
filename = meshes/index.buf
"""


def _draws(tmp_path, ini, kernel=SKINNING_TEMPLATE, handlers=HANDLER_IDS, kernels=None):
    (tmp_path / "shaders").mkdir()
    for name, text in {"skin": kernel, "palette": PALETTE_TEMPLATE, "gather": GATHER_TEMPLATE,
                       "import": IMPORT_TEMPLATE, "clear": CLEAR_TEMPLATE, **(kernels or {})}.items():
        (tmp_path / "shaders" / f"{name}.hlsl").write_text(text)
    (tmp_path / "mod.ini").write_text(ini)
    sections = parse_sections(str(tmp_path / "mod.ini"))
    groups = build_draw_groups(
        sections, extract_resources(sections),
        resource_source=DirectoryModSource(tmp_path), handlers=handlers)
    return [draw for group in groups for draw in group["draws"]]


def _draw_positions(tmp_path, ini, kernel=SKINNING_TEMPLATE, handlers=HANDLER_IDS):
    return [draw.position_file for draw in _draws(tmp_path, ini, kernel, handlers)]


@pytest.mark.parametrize("change,accepted", [
    ("template", True),
    ("comments_and_spacing", True),
    ("handler_disabled", False),
    ("edited_kernel", False),
    ("shader_macro", False),
    ("not_dispatched", False),
    ("second_writer", False),
    ("pool_copied_into", False),
    ("pool_not_uav_buffer", False),
    ("pool_other_stride", False),
    ("output_slot_unbound", False),
    ("conditional_output", False),
    ("unrelated_previous_pool", False),
    ("position_input_rewritten", False),
    ("position_input_without_file", False),
])
def test_pool_stands_for_its_exported_vertices_only_for_the_exact_kernel(
        tmp_path, change, accepted):
    ini, kernel, handlers = _INI, SKINNING_TEMPLATE, HANDLER_IDS
    if change == "comments_and_spacing":
        kernel = "// reference\n" + kernel.replace("\n", "\n\n")
    elif change == "handler_disabled":
        handlers = HANDLER_IDS - {"compute_pool_skin"}
    elif change == "edited_kernel":
        kernel = kernel.replace("vertex * 40", "vertex * 36", 1)
    elif change == "shader_macro":
        kernel = "#define Position Blend\n" + kernel
    elif change == "not_dispatched":
        ini = ini.replace("run = CustomShaderSkin\n", "")
    elif change == "second_writer":
        ini += "[CommandListOther]\ncs-u0 = ref PoolOut[$slot]\n"
    elif change == "pool_copied_into":
        ini += "[CommandListOther]\nPoolOut = copy ResourceSkinBlend\n"
    elif change == "pool_not_uav_buffer":
        ini = ini.replace("type = RWByteAddressBuffer", "type = Buffer")
    elif change == "pool_other_stride":
        ini = ini.replace("stride = 40\narray", "stride = 48\narray")
    elif change == "output_slot_unbound":
        ini = ini.replace("cs-u0 = ref PoolOut[$slot]\n", "")
    elif change == "conditional_output":
        ini = ini.replace("cs-u0 = ref PoolOut[$slot]\n", "if $slot\ncs-u0 = ref PoolOut[$slot]\nendif\n")
    elif change == "unrelated_previous_pool":
        ini = ini.replace("cs-u1 = ref PoolOut[$previous]", "cs-u1 = ref ResourceSkinBlend")
    elif change == "position_input_rewritten":
        ini += "[CommandListOther]\nResourceSkinPosition = copy ResourceSkinBlend\n"
    elif change == "position_input_without_file":
        ini = ini.replace("filename = meshes/skin-position.buf", "")
    positions = _draw_positions(tmp_path, ini, kernel, handlers)
    assert positions == (["meshes/skin-position.buf"] if accepted else [])


# The whole chain: two components, each imported at its own Blend pass, gathered into one
# pool, palette built per component, skinned into the vertex pool.
_MERGED_INI = _INI.replace(
    "run = CustomShaderSkin\n\n[CustomShaderSkin]",
    "run = CustomShaderGather\nrun = CustomShaderPalette\nrun = CustomShaderSkin\n\n[CustomShaderSkin]",
).replace(
    "cs-t1 = ref ResourceSkinPosition\n",
    "cs-t0 = ref ResourcePalette\ncs-t1 = ref ResourceSkinPosition\n",
).replace(
    "cs-t2 = ref ResourceSkinBlend\n",
    "cs-t2 = ref ResourceSkinBlend\ncs-t3 = ref ResourceSkinParams\n",
) + """
[TextureOverrideOtherBlend]
hash = 33333333
if DRAW_TYPE == 2 || DRAW_TYPE == 4
	checktextureoverride = ib
elif DRAW_TYPE == 1 && VERTEX_COUNT == 100
	run = CommandListSkinOther
endif

[TextureOverrideAaaaBlend]
hash = 44444444
if DRAW_TYPE == 2 || DRAW_TYPE == 4
	checktextureoverride = ib
elif DRAW_TYPE == 1 && VERTEX_COUNT == 200
	run = CommandListSkinAaaa
endif

[CommandListSkinOther]
ResourceInput = ref vs-t0
$table = 0
run = CommandListImport

[CommandListSkinAaaa]
ResourceInput = ref vs-t0
$table = 1
run = CommandListImport

[CommandListImport]
x0 = $restored
z0 = $table
run = CustomShaderImport

[CustomShaderImport]
cs = shaders/import.hlsl
cs-t0 = ref ResourceInput
cs-t1 = ref ResourceComponents
cs-t2 = ref ResourceInstanceParams
cs-u0 = ref ResourceStore
dispatch = 2, 1, 1

[CustomShaderClear]
cs = shaders/clear.hlsl
cs-t0 = ref ResourceInstanceParams
cs-u0 = ref ResourceStore
cs-u1 = ref ResourceRecords
cs-u2 = ref ResourceOwners
dispatch = 1, 1, 1

[CustomShaderGather]
cs = shaders/gather.hlsl
cs-t0 = ref ResourceStore
cs-t1 = ref ResourceComponents
cs-t2 = ref ResourceInstanceParams
cs-t3 = ref ResourceChoice
cs-u0 = ref ResourcePool
dispatch = 1, 1, 1

[CustomShaderPalette]
cs = shaders/palette.hlsl
cs-t0 = ref ResourcePool
cs-t1 = ref ResourceComponents
cs-t2 = ref ResourceDrawnParams
cs-u0 = ref ResourcePalette
dispatch = 1, 1, 1

[ResourceInput]
[ResourceStore]
type = RWBuffer
[ResourcePool]
type = RWBuffer
[ResourcePalette]
type = RWBuffer
[ResourceChoice]
type = RWBuffer
[ResourceRecords]
type = RWBuffer
[ResourceOwners]
type = RWBuffer

[ResourceComponents]
type = Buffer
format = R32G32B32A32_UINT
data = 0 10 0 1 0 0 0 0 10 6 0 1 0 10 0 0

[ResourceDrawnParams]
type = Buffer
format = R32G32B32A32_UINT
data = 1 2 16 0

[ResourceInstanceParams]
type = Buffer
format = R32G32B32A32_UINT
data = 1 2 4 49

[ResourceSkinParams]
type = Buffer
format = R32G32B32A32_UINT
data = 100 32 65536 16
"""
_LAYOUT = (("33333333", 0, 10), ("44444444", 10, 6))


@pytest.mark.parametrize("change,layout", [
    ("template", _LAYOUT),
    ("unrelated_write_order", _LAYOUT),
    ("edited_palette_kernel", ()),
    ("edited_gather_kernel", ()),
    ("edited_import_kernel", ()),
    ("palette_not_dispatched", ()),
    ("palette_second_writer", ()),
    ("pool_second_writer", ()),
    ("store_second_writer", ()),
    ("components_rewritten", ()),
    ("import_input_rewritten", ()),
    ("table_written_elsewhere", ()),
    ("unguarded_blend_pass", ()),
    ("both_hashes_one_table", ()),
    ("overlapping_components", ()),
    ("other_blend_layout", ()),
    ("drawn_table_unknown", ()),
])
def test_merged_pool_layout_needs_the_whole_reference_chain(tmp_path, change, layout):
    ini, kernels = _MERGED_INI, {}
    if change == "unrelated_write_order":
        ini = ini.replace("x0 = $restored\nz0 = $table", "x0 = $restored\nz0 = $restored\nz0 = $table")
    elif change == "edited_palette_kernel":
        kernels["palette"] = PALETTE_TEMPLATE.replace("k * 2 + 1", "k * 2 + 0")
    elif change == "edited_gather_kernel":
        kernels["gather"] = GATHER_TEMPLATE.replace("bone - entry.x", "bone - entry.x + 1")
    elif change == "edited_import_kernel":
        kernels["import"] = IMPORT_TEMPLATE.replace("base + 1 + bone * 3", "base + 2 + bone * 3")
    elif change == "palette_not_dispatched":
        ini = ini.replace("run = CustomShaderPalette\n", "")
    elif change == "palette_second_writer":
        ini += "[CommandListOther]\nResourcePalette = copy ResourceStore\n"
    elif change == "pool_second_writer":
        ini += "[CommandListOther]\ncs-u0 = ref ResourcePool\n"
    elif change == "store_second_writer":
        ini += "[CommandListOther]\nResourceStore = copy ResourcePool\n"
    elif change == "components_rewritten":
        ini += "[CommandListOther]\nResourceComponents = copy ResourcePool\n"
    elif change == "import_input_rewritten":
        ini += "[CommandListOther]\nResourceInput = copy ResourcePool\n"
    elif change == "table_written_elsewhere":
        ini += "[CommandListOther]\n$table = 1\n"
    elif change == "unguarded_blend_pass":
        ini = ini.replace("elif DRAW_TYPE == 1 && VERTEX_COUNT == 200", "elif VERTEX_COUNT == 200")
    elif change == "both_hashes_one_table":
        ini = ini.replace("$table = 1", "$table = 0")
    elif change == "overlapping_components":
        ini = ini.replace("data = 0 10 0 1 0 0 0 0 10 6 0 1", "data = 0 12 0 1 0 0 0 0 10 6 0 1")
    elif change == "other_blend_layout":
        ini = ini.replace("data = 100 32 65536 16", "data = 100 32 65536 12")
    elif change == "drawn_table_unknown":
        ini = ini.replace("data = 1 2 16 0", "data = 5 2 16 0")
    draws = _draws(tmp_path, ini, kernels=kernels)
    assert [draw.position_file for draw in draws] == ["meshes/skin-position.buf"]
    assert draws[0].skinning_merged_layout == layout
    if layout:
        assert draws[0].skinning_resolution["resolution_source"] == "verified_zzz_merged"
        assert draws[0].skinning_source.file == "meshes/skin-blend.buf"
