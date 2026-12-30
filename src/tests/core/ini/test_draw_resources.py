"""File-backed geometry-resource resolution boundaries."""

import pytest

from core.mod_source import DirectoryModSource
from core.ini.draw_groups import build_draw_groups
from core.ini.draw_resources import (
    _collect_resource_copy_sources, _collect_resource_descriptor_sources,
    _ib_index_size,
    _resolve_component_buffers,
)
from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.sections import ResourceTable, extract_resources, parse_sections


@pytest.mark.parametrize("binding", [
    "vb0 = ResourceSaved",
    "vb0 = ResourcePrevious\nvb3 = ResourceSaved",
])
def test_saved_vertex_buffer_only_applies_between_bind_and_restore(binding):
    sections = parse_sections("model.ini", text="""
[ResourceBodyPosition]
filename = body.buf
stride = 40
[ResourceLegsPosition]
filename = legs.buf
stride = 40
[ResourceSaved]
[ResourceKeep]
[ResourceUV]
filename = uv.buf
stride = 20
[ResourceBodyIB]
filename = body.ib
format = R32_UINT
[ResourceLegsIB]
filename = legs.ib
format = R32_UINT
[ResourceBodyBlend]
filename = body_blend.buf
stride = 32
[ResourceLegsBlend]
filename = legs_blend.buf
stride = 32
[TextureOverrideModelBodyBlend]
hash = 11111111
vb2 = ResourceBodyBlend
vb0 = ResourceBodyPosition
draw = 4, 0
[TextureOverrideModelLegsBlend]
hash = 22222222
vb2 = ResourceLegsBlend
vb0 = ResourceLegsPosition
draw = 4, 0
[TextureOverrideModelLegsTexcoord]
vb1 = ResourceUV
[CommandListDefaults]
vb0 = ResourceLegsPosition
vb1 = ResourceUV
[TextureOverrideModelBodyIB]
ib = ResourceBodyIB
ResourceSaved = ref vb0
ResourcePrevious = ref vb3
[TextureOverrideModelLegsIB]
ib = ResourceLegsIB
drawindexed = 3, 0, 0
ResourceKeep = ref vb0
{binding}
vb1 = ResourceUV
ib = ResourceBodyIB
drawindexed = 3, 0, 0
vb0 = ResourceKeep
ib = ResourceLegsIB
drawindexed = 3, 3, 0
""".format(binding=binding))
    draws = build_draw_groups(sections, extract_resources(sections))[0]["draws"]
    assert [(draw.ib_file, draw.position_file) for draw in draws] == [
        ("legs.ib", "legs.buf"), ("body.ib", "body.buf"), ("legs.ib", "legs.buf")]
    assert [(draw.skinning_source.file, draw.skinning_source.native_palette_hashes)
            for draw in draws] == [
        ("legs_blend.buf", ("22222222",)), ("body_blend.buf", ("11111111",)),
        ("legs_blend.buf", ("22222222",))]


def test_previous_stream_requires_reciprocal_binding_and_unique_writer():
    sections = parse_sections("model.ini", text="""
[TextureOverridePartPosition]
vb0 = ResourcePosition
[TextureOverridePartIB]
ResourceCurrent = ref vb0
ResourcePrevious = ref vb3
ResourceOther = ref vb0
ResourceShared = ref vb3
[CommandListOverwrite]
ResourceShared = ref vb3
""")
    resources = extract_resources(sections)
    scanned = _scan_sections_for_draws(sections, resources=resources)
    capture = _resolve_component_buffers(scanned, resources, {}, sections=sections)["captured_position"]
    assert capture({0: "ResourcePrevious"}) is None
    assert capture({0: "ResourcePrevious", 3: "ResourceOther"}) is None
    assert capture({0: "ResourceShared", 3: "ResourceOther"}) is None


def test_shape_dispatch_rest_stream_survives_copy_and_local_vertex_override():
    sections = parse_sections("model.ini", text=r"""
[ResourceDetail]
filename = detail.buf
format = DXGI_FORMAT_R32G32B32_FLOAT
stride = 12
[ResourceBase]
filename = base.buf
format = DXGI_FORMAT_R32G32B32_FLOAT
stride = 12
[ResourceScratch]
type = RWBuffer
format = R32_FLOAT
[ResourceResult]
[ResourceAlias]
[ResourceUV]
filename = uv.buf
stride = 8
[ResourceIndices]
filename = mesh.buf
format = DXGI_FORMAT_R32_UINT

[TextureOverrideCallback]
if $enabled
    cs-t6 = ResourceDetail
    cs-u6 = ref ResourceScratch
    run = CommandListApply
    ResourceResult = copy ResourceScratch
    ResourceAlias = ref ResourceResult
endif
[CommandListApply]
cs-t6 = ref ResourceBase
run = CustomShader\WWMIv1\ShapeKeyApplier
cs-t6 = null
[CommandListShared]
vb0 = ResourceAlias
vb1 = ResourceUV
ib = ResourceIndices
[TextureOverridePart]
run = CommandListShared
drawindexed = 3, 0, 0
vb0 = ResourceDetail
drawindexed = 3, 3, 0
""")
    group, = build_draw_groups(sections, extract_resources(sections))
    assert group["position_file"] == "base.buf"
    assert [draw.position_file for draw in group["draws"]] == ["base.buf", "detail.buf"]

    sections["TextureOverrideOther"] = [
        "cs-t6 = ResourceDetail", "cs-u6 = ResourceScratch",
        r"run = CustomShader\WWMIv1\ShapeKeyApplier",
        "ResourceResult = copy ResourceScratch",
    ]
    resources = extract_resources(sections)
    scanned = _scan_sections_for_draws(sections)
    resolved = _resolve_component_buffers(
        scanned, resources, _collect_resource_copy_sources(sections, resources))
    assert resolved["global_position"] == "ResourceAlias"
    assert not resolved["resolve_vertex_info"]("ResourceAlias").get("filename")


@pytest.mark.parametrize("commands, expected", [
    (r"run = CustomShader\WWMIv1\ShapeKeyApplier", {"resourcebase"}),
    (r"run = CustomShader\WWMIv1\SkeletonRemapper", set()),
    ("run = CustomShaderUnknown\n" r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("cs-u6 = null\n" r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("cs-u6 = ResourceOther\n" r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("cs-t6 = null\n" r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("cs-u6 = copy ResourceOut\n" r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("if $mode\ncs-t6 = ResourceOther\nendif\n"
     r"run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("$mode = 1\nif $mode == 1\ncs-t6 = ResourceOther\nendif\n"
     r"run = CustomShader\WWMIv1\ShapeKeyApplier", {"resourceother"}),
    ("if $mode\ncs-t6 = ResourceOther\nelse\ncs-t6 = ResourceOther\nendif\n"
     r"run = CustomShader\WWMIv1\ShapeKeyApplier", {"resourceother"}),
    (r"post run = CustomShader\WWMIv1\ShapeKeyApplier", set()),
    ("run = CustomShader\\WWMIv1\\ShapeKeyApplier\ncs-t6 = ResourceOther\n"
     r"run = CustomShader\WWMIv1\ShapeKeyApplier", {"resourcebase"}),
])
def test_shape_copy_requires_live_bindings_at_framework_dispatch(commands, expected):
    sections = parse_sections("model.ini", text=f"""
[TextureOverrideApply]
cs-t6 = ResourceBase
cs-u6 = ResourceOut
{commands}
ResourceResult = copy ResourceOut
""")
    scanned = _scan_sections_for_draws(sections)
    assert scanned.shape_position_copies.get("resourceresult", set()) == expected


def test_resource_lookup_exact_spelling_and_sibling_isolation():
    records = {
        "ResourceStream": {"filename": "first.buf", "stride": 12},
        "RESOURCESTREAM": {"filename": "second.buf", "stride": 40},
        "ResourceEmpty": {},
        "RESOURCEEMPTY": {"filename": "other.buf"},
    }
    resources = ResourceTable.normalize(records)
    assert ResourceTable.normalize(resources) is resources
    assert resources.get_ci("resourceStream")["filename"] == "first.buf"
    assert resources.get_ci("ResourceEmpty") == {}
    resolved = _resolve_component_buffers({}, resources, {})
    for name, filename in [("ResourceStream", "first.buf"),
                           ("RESOURCESTREAM", "second.buf"),
                           ("resourcestream", "first.buf")]:
        assert resolved["resolve_vertex_info"](name)["filename"] == filename
    sibling = ResourceTable({"ResourceStream": {"filename": "sibling.buf"}})
    assert sibling.get_ci("resourcestream")["filename"] == "sibling.buf"
    assert resources.get_ci("resourcestream")["filename"] == "first.buf"


def test_declaring_b_suffixed_resource_does_not_resolve_base_resource():
    resources = ResourceTable({
        "ResourcePosition.B": {
            "filename": "position-rest.buf", "stride": 12},
    })
    resolved = _resolve_component_buffers({}, resources, {})

    assert resolved["resolve_vertex_info"]("ResourcePosition") == {}
    assert _ib_index_size("DXGI_FORMAT_R16_UINT") == 2
    assert _ib_index_size("DXGI_FORMAT_R32_UINT") == 4


def test_b_suffixed_resource_resolves_through_authored_copy():
    sections = parse_sections("source-01.ini", text="""
[Present]
ResourcePosition = copy ResourcePosition.B

[ResourcePosition]
[ResourcePosition.B]
filename = position-rest.buf
stride = 12
""")
    resources = extract_resources(sections)
    copy_sources = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers({}, resources, copy_sources)

    assert resolved["resolve_vertex_info"]("ResourcePosition") == {
        "filename": "position-rest.buf", "stride": 12,
    }


@pytest.mark.parametrize("declared_exists, copies, expected", [
    (True, ("ResourceBase",), "position.buf"),
    (False, ("ResourceBase",), "base.buf"),
    (False, ("ResourceAbsent", "ResourceBase"), "base.buf"),
    (False, ("ResourceAbsent",), "position.buf"),
    (False, ("ResourcePosition",), "position.buf"),
    (False, (), "position.buf"),
])
def test_missing_declared_buffer_uses_only_available_authored_copies(
        tmp_path, declared_exists, copies, expected):
    (tmp_path / "base.buf").write_bytes(b"base")
    if declared_exists:
        (tmp_path / "position.buf").write_bytes(b"position")
    resources = ResourceTable({
        "ResourcePosition": {"filename": "position.buf", "stride": 40},
        "ResourceBase": {"filename": "base.buf", "stride": 12},
        "ResourceAbsent": {"filename": "absent.buf", "stride": 12},
    })
    copy_sources = {"resourceposition": list(copies)}
    resolved = _resolve_component_buffers(
        {}, resources, copy_sources,
        resource_source=DirectoryModSource(tmp_path))

    assert resolved["resolve_vertex_info"]("ResourcePosition") == {
        "filename": expected, "stride": 40 if expected == "position.buf" else 12,
    }
    assert resources["ResourcePosition"]["filename"] == "position.buf"
    detached = _resolve_component_buffers({}, resources, copy_sources)
    assert detached["resolve_vertex_info"]("ResourcePosition")["filename"] == \
        "position.buf"


@pytest.mark.parametrize("commands, second_file, expected", [
    ("ResourcePosition = copy ResourceB", "alternate.buf", "missing.buf"),
    ("if $mode == 1\nResourcePosition = copy ResourceB\nendif",
     "alternate.buf", "missing.buf"),
    ("ResourcePosition = copy ResourceB", "./base.buf", "base.buf"),
    ("if $mode == 1\nResourcePosition = copy ResourceB\nendif",
     "./base.buf", "base.buf"),
    ("ResourcePosition = copy ResourceAlias\n[CommandListCopies]\n"
     "ResourceAlias = copy ResourceA\nResourceAlias = copy ResourceB",
     "alternate.buf", "missing.buf"),
])
def test_missing_buffer_copy_fallback_rejects_ambiguous_sources(
        tmp_path, commands, second_file, expected):
    for name in ("base.buf", "alternate.buf"):
        (tmp_path / name).write_bytes(b"buffer")
    sections = parse_sections("source-01.ini", text=f"""
[ResourcePosition]
filename = missing.buf
stride = 12
[Present]
ResourcePosition = copy ResourceA
{commands}
[ResourceA]
filename = base.buf
stride = 12
[ResourceB]
filename = {second_file}
stride = 12
""")
    resources = extract_resources(sections)
    resolved = _resolve_component_buffers(
        {}, resources, _collect_resource_copy_sources(sections, resources),
        sections=sections, resource_source=DirectoryModSource(tmp_path))

    assert resolved["resolve_vertex_info"]("ResourcePosition")["filename"] == expected
    assert resources["ResourcePosition"]["filename"] == "missing.buf"


@pytest.mark.parametrize("reference", ("reference", "copy reference"))
@pytest.mark.parametrize("phase", ("", "post "))
def test_resource_reference_alias_resolves_file_backed_source(reference, phase):
    sections = parse_sections("source-01.ini", text=f"""
[Present]
{phase}ResourcePosition = {reference} ResourcePosition.B

[ResourcePosition]
[ResourcePosition.B]
filename = position-rest.buf
stride = 12
""")
    resources = extract_resources(sections)
    copy_sources = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers({}, resources, copy_sources)

    assert copy_sources["resourceposition"] == ["ResourcePosition.B"]
    assert resolved["resolve_vertex_info"]("ResourcePosition") == {
        "filename": "position-rest.buf", "stride": 12,
    }


@pytest.mark.parametrize("phase", ("", "post "))
def test_copy_description_alias_is_collected_as_descriptor_only(phase):
    sections = parse_sections("source-01.ini", text=f"""
[CommandListRemap]
{phase}ResourceBlendOverride = copy_description ResourceBlendSource

[ResourceBlendSource]
format = DXGI_FORMAT_R8_UINT
stride = 16
""")

    assert _collect_resource_descriptor_sources(sections) == {
        "resourceblendoverride": ["ResourceBlendSource"],
    }


def test_uav_resource_copy_chain_resolves_file_backed_source():
    sections = parse_sections("source-01.ini", text="""
[CustomShaderA]
cs-u5 = copy ResourcePosition.2
ResourcePosition.1 = ref cs-u5

[CustomShaderB]
cs-u5 = copy ResourcePosition.1
ResourcePosition = ref cs-u5

[ResourcePosition]
[ResourcePosition.1]
[ResourcePosition.2]
stride = 40
filename = Position.buf
""")
    resources = extract_resources(sections)
    copy_sources = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers(
        _scan_sections_for_draws(sections), resources, copy_sources)

    assert resolved["resolve_vertex_info"]("ResourcePosition") == {
        "stride": 40, "filename": "Position.buf",
    }


@pytest.mark.parametrize("blend_stride,expected", [
    # Guarded Position inputs stay ordered alternatives behind the copied-back
    # scratch UAV; the UAV's initial copy of the output adds no data edge.
    (32, ["ResourcePositionA", "ResourcePositionB"]),
    # Without a 32-byte Blend input the dispatch is not a skinning pass.
    (20, None),
])
def test_copied_skinning_uav_resolves_to_its_position_inputs(blend_stride, expected):
    sections = parse_sections("source-01.ini", text=f"""
[CommandListSkin]
cs-t0 = copy vs-t0
if $shape == 0
    cs-t1 = copy ResourcePositionA
else
    cs-t1 = copy ResourcePositionB
endif
cs-t2 = copy ResourceBlend
cs-u0 = copy ResourcePosed
run = CustomShaderSkin
ResourcePosed = copy cs-u0
cs-u0 = null

[ResourcePosed]
type = Buffer
stride = 40
array = 4

[ResourcePositionA]
stride = 40
filename = position-a.buf

[ResourcePositionB]
stride = 40
filename = position-b.buf

[ResourceBlend]
stride = {blend_stride}
filename = blend.buf
""")
    resources = extract_resources(sections)
    copy_sources = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers(
        _scan_sections_for_draws(sections), resources, copy_sources)

    assert copy_sources.get("resourceposed") == expected
    assert resolved["resolve_vertex_info"]("ResourcePosed").get("filename") == (
        "position-a.buf" if expected else None)


def test_uav_null_clears_the_tracked_resource_source():
    sections = parse_sections("source-01.ini", text="""
[CustomShader]
cs-u5 = copy ResourceA
cs-u5 = null
ResourceB = ref cs-u5

[ResourceA]
filename = a.buf
""")

    copy_sources = _collect_resource_copy_sources(
        sections, extract_resources(sections))

    assert "resourceb" not in copy_sources


@pytest.mark.parametrize("layout,declared,expected_stride,expected_format", [
    ("stride = 40", {"stride": 40}, 40, None),
    ("stride = 40\nformat = R32G32B32_FLOAT",
     {"stride": 40, "format": "R32G32B32_FLOAT"}, 40, "R32G32B32_FLOAT"),
    ("", {}, 4, "R32_FLOAT"),
])
def test_copied_compute_output_keeps_declared_vertex_layout(
        layout, declared, expected_stride, expected_format):
    sections = parse_sections("source-01.ini", text=f"""
[ResourceOutput]
type = Buffer
{layout}

[ResourceScalarInput]
type = Buffer
stride = 4
format = R32_FLOAT
filename = position.buf

[CommandListTransform]
cs-u5 = copy ResourceScalarInput
ResourceOutput = copy cs-u5
cs-u5 = null
""")
    resources = extract_resources(sections)
    copies = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers({}, resources, copies, sections=sections)
    output = resolved["resolve_vertex_info"]("ResourceOutput")

    assert resources.get_ci("ResourceOutput") == declared
    assert output["filename"] == "position.buf"
    assert output["stride"] == expected_stride
    assert output.get("format") == expected_format


def test_uav_resource_tracking_is_isolated_between_sections():
    sections = parse_sections("source-01.ini", text="""
[CustomShaderA]
cs-u5 = copy ResourceA

[CustomShaderB]
ResourceB = ref cs-u5

[ResourceA]
filename = a.buf
""")

    copy_sources = _collect_resource_copy_sources(
        sections, extract_resources(sections))

    assert "resourceb" not in copy_sources


def test_runtime_wwmi_blend_override_uses_authored_descriptor():
    sections = parse_sections("source-01.ini", text="""
[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
vb4 = ResourceBlendBufferOverride
drawindexed = 3, 0, 0

[CommandListRemap]
cs-t35 = ref ResourceBlendRemapVertexVGBuffer
ResourceRemappedBlendBufferRW = copy ResourceBlendBufferNoStride
ResourceRemappedBlendBufferComponent = copy ResourceRemappedBlendBufferRW
ResourceRemappedBlendBufferComponent = copy_desc ResourceBlendBuffer
ResourceBlendBufferOverride = ref ResourceRemappedBlendBufferComponent

[ResourceComponent01IB]
filename = Meshes/Index.buf
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = Meshes/Position.buf
stride = 12

[ResourceComponent01Texcoord]
filename = Meshes/TexCoord.buf
stride = 20

[ResourceBlendBufferOverride]

[ResourceRemappedBlendBufferComponent]

[ResourceRemappedBlendBufferRW]

[ResourceBlendBufferNoStride]
filename = Meshes/BlendContent.buf

[ResourceBlendBuffer]
filename = Meshes/BlendDescriptor.buf
format = DXGI_FORMAT_R8_UINT
stride = 16

[ResourceBlendRemapVertexVGBuffer]
filename = Meshes/BlendRemapVertexVG.buf
format = DXGI_FORMAT_R16_UINT
stride = 16
""")
    resources = extract_resources(sections)
    scanned = _scan_sections_for_draws(sections)
    copy_sources = _collect_resource_copy_sources(sections, resources)
    resolved = _resolve_component_buffers(
        scanned, resources, copy_sources, sections=sections)

    assert copy_sources["resourceremappedblendbuffercomponent"] == [
        "ResourceRemappedBlendBufferRW",
    ]
    assert resolved["resolve_vertex_info"](
        "ResourceBlendBufferOverride") == {
            "filename": "Meshes/BlendContent.buf",
            "format": "DXGI_FORMAT_R8_UINT",
            "stride": 16,
        }
    assert not resolved["vertex_binding_index"]._resource_connected(
        "ResourceRemappedBlendBufferComponent", "ResourceBlendBuffer")

    group = build_draw_groups(sections, resources)[0]
    assert group["draws"][0].skinning_source.file == \
        "Meshes/BlendContent.buf"
    assert group["draws"][0].skinning_source.encoding == "wwmi_u8_8"
    assert group["draws"][0].skinning_source.vertex_vg_file == \
        "Meshes/BlendRemapVertexVG.buf"
    assert group["draws"][0].skinning_source.bone_id_namespace == \
        "wwmi_vertex_vg"


@pytest.mark.parametrize("suffix", [
    "LOD0",
    ".LOD0",
    "SomethingBlend"
])
def test_component_roles_allow_trailing_text(suffix):
    sections = parse_sections("source-01.ini", text=f"""
[TextureOverrideComponent01Blend{suffix}]
vb0 = ResourcePosition
vb1 = ResourceTexcoord

[TextureOverrideComponent01Position{suffix}]
vb0 = ResourcePosition

[TextureOverrideComponent01Texcoord{suffix}]
vb1 = ResourceTexcoord

[ResourcePosition]
filename = Meshes/Position.buf
stride = 12

[ResourceTexcoord]
filename = Meshes/Texcoord.buf
stride = 20
""")
    resolved = _resolve_component_buffers(
        _scan_sections_for_draws(sections), extract_resources(sections), {})

    assert resolved["component_buffers"] == {
        "component01": {
            "position": "ResourcePosition",
            "texcoord": "ResourceTexcoord",
        },
    }
    assert resolved["component_vertex_resources"]["component01"] == {
        0: "ResourcePosition",
        1: "ResourceTexcoord",
    }
    assert resolved["component_blend_vertex_resources"]["component01"] == {
        0: "ResourcePosition",
        1: "ResourceTexcoord",
    }


def test_component_role_words_inside_component_use_sibling_evidence():
    sections = parse_sections("source-01.ini", text="""
[TextureOverrideBlendComponent01BlendLOD0]
vb0 = ResourcePosition
vb1 = ResourceTexcoord

[TextureOverrideBlendComponent01PositionLOD0]
vb0 = ResourcePosition

[TextureOverrideBlendComponent01TexcoordLOD0]
vb1 = ResourceTexcoord

[ResourcePosition]
filename = Meshes/Position.buf
stride = 12

[ResourceTexcoord]
filename = Meshes/Texcoord.buf
stride = 20
""")
    resolved = _resolve_component_buffers(
        _scan_sections_for_draws(sections), extract_resources(sections), {})

    assert resolved["component_buffers"] == {
        "blendcomponent01": {
            "position": "ResourcePosition",
            "texcoord": "ResourceTexcoord",
        },
    }
