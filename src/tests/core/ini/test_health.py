"""Focused coverage for the conservative INI health report."""

import json
import os
import tempfile
import zipfile


from app.mods import loader as mod_loader
from core.ini.health import analyze_mod
from core.mod_source import ZipModSource


def _write(path, value, binary=False):
    mode = "wb" if binary else "w"
    kwargs = {} if binary else {"encoding": "utf-8", "newline": ""}
    with open(path, mode, **kwargs) as fh:
        fh.write(value)


def _codes(report):
    return [item["code"] for item in report["issues"]]


def test_control_support_diagnostics_follow_staged_state_and_archive_identity(tmp_path):
    text = """[Constants]
global persist $Mode = 0
global persist $Amount = 0
[CommandList Actions]
if $Picked == 11
$Mode = $Mode + $Direction
if $Mode > 2
$Mode = 0
endif
elif $Picked == 19
$Aux = 1 - $Aux
endif
[CommandList Update]
if $Amount < 0
$Amount = 0
elif $Amount > 1
$Amount = 1
endif
[CustomShader Deform]
cs = shader.hlsl
x3 = $Amount
dispatch = 1, 1, 1
"""
    path = tmp_path / 'config.ini'
    path.write_text(text, encoding='utf-8')
    root = str(tmp_path)

    def support_issues(report):
        return [item for item in report['issues'] if item['code'] in {
            'unsupported_menu_action', 'unsupported_shader_control'}]

    original = support_issues(analyze_mod(root))
    assert [(item['code'], item['variable'], item['ini']) for item in original] == [
        ('unsupported_menu_action', 'Mode', 'config.ini'),
        ('unsupported_menu_action', 'Aux', 'config.ini'),
        ('unsupported_shader_control', 'Amount', 'config.ini')]
    assert original[0]['slot'] == 11
    assert original[1]['reason'] == 'insufficient_menu_actions'
    assert original[2]['register'] == 'x3'
    assert (original[2]['min'], original[2]['max']) == (0, 1)
    assert all(item['category'] == 'viewer' and item['line'] > 0 for item in original)

    staged = text.replace('$Mode + $Direction', '$Mode + 1')
    staged = staged.replace('x3 = $Amount', 'x3 = 0')
    assert support_issues(analyze_mod(root, overrides={str(path): staged})) == []
    assert support_issues(analyze_mod(root)) == original
    assert path.read_text(encoding='utf-8') == text

    archive = tmp_path / 'generated.zip'
    with zipfile.ZipFile(archive, 'w') as stream:
        stream.writestr('config.ini', text)
    archive_report = analyze_mod(str(archive))
    assert support_issues(archive_report) == original


def test_structure_resource_and_file_findings():
    with tempfile.TemporaryDirectory() as tmp:
        ini = os.path.join(tmp, "mod.ini")
        _write(ini, (
            "[TextureOverrideComponent01]\n"
            "if $x == 1\n"
            "ib = ResourceComponent01IB\n"
            "endif\n"
            "endif\n"
            "vb0 = ResourceNoSection\n"
            "[ResourceComponent01IB]\n"
            "filename = missing.buf\n"
            "stride = 0\n"
            "[ResourceUnused]\n"
            "filename = spare.buf\n"))
        _write(os.path.join(tmp, "spare.buf"), b"x", binary=True)
        _write(os.path.join(tmp, "orphan.dds"), b"x", binary=True)
        report = analyze_mod(tmp)
        codes = _codes(report)

    assert ("malformed_condition_nesting" in codes), ("unmatched endif is reported")
    nesting = next(item for item in report["issues"]
                   if item["code"] == "malformed_condition_nesting")
    assert (nesting["severity"] == "error"), ("malformed condition nesting has error severity")
    assert (nesting["line"] == 5 and nesting["source"] == "endif"), ("condition error has a 1-based line and source excerpt")
    assert nesting["reason"] == "endif_without_if"
    assert ("missing_resource_section" in codes), ("direct local buffer binding without a declaration is reported")
    assert ("missing_resource_file" in codes), ("used resource with a missing file is an error")
    assert ("invalid_resource_stride" in codes), ("used resource with non-positive stride is an error")
    stride = next(item for item in report["issues"]
                  if item["code"] == "invalid_resource_stride")
    assert stride["stride"] == "0"
    assert ("unused_resource_section" in codes), ("unreferenced resource declaration is reported")
    assert ("unreferenced_asset_file" in codes), ("asset not declared by an active INI is reported")




def test_reference_graph_case_exactness_and_comments():
    with tempfile.TemporaryDirectory() as tmp:
        ini = os.path.join(tmp, "mod.ini")
        _write(ini, (
            "[TextureOverrideComponent01]\n"
            "ib = resourceRuntime\n"
            "; ib = ResourceCommented\n"
            "[ResourceRuntime]\n"
            "source = RESOURCEBridge\n"
            "[ResourceBridge]\n"
            "source = ResourceComponent01IB\n"
            "[ResourceComponent01]\n"
            "filename = component01.buf\n"
            "[ResourceComponent01IB]\n"
            "filename = component01_ib.buf\n"
            "[ResourceCommented]\n"
            "filename = commented.buf\n"))
        for name in ("component01.buf", "component01_ib.buf", "commented.buf"):
            _write(os.path.join(tmp, name), b"x", binary=True)
        report = analyze_mod(tmp)
        unused = {item["resource"] for item in report["issues"]
                  if item["code"] == "unused_resource_section"}

    assert ("ResourceRuntime" not in unused and "ResourceBridge" not in unused
          and "ResourceComponent01IB" not in unused), ("case-insensitive transitive resource references are followed")
    assert ("ResourceComponent01" in unused), ("resource names are matched exactly, not by prefix")
    assert ("ResourceCommented" in unused), ("commented references do not make a resource used")


def test_resource_reachability_follows_authored_edges_only():
    with tempfile.TemporaryDirectory() as tmp:
        _write(os.path.join(tmp, "mod.ini"), (
            "[TextureOverrideComponent01]\n"
            "ib = ResourcePosition\n"
            "[ResourcePosition]\n"
            "[ResourcePosition.B]\n"
            "filename = pose.buf\n"
            "[Present]\n"
            "ResourceCopied = copy ResourceCopied.B\n"
            "[ResourceCopied]\n"
            "[ResourceCopied.B]\n"
            "filename = copied-pose.buf\n"
            "[ResourceCycleA]\n"
            "source = ResourceCycleB\n"
            "[ResourceCycleB]\n"
            "source = ResourceCycleA\n"
            "[ResourceSelf]\n"
            "source = ResourceSelf\n"))
        _write(os.path.join(tmp, "pose.buf"), b"x", binary=True)
        _write(os.path.join(tmp, "copied-pose.buf"), b"x", binary=True)
        report = analyze_mod(tmp)
        unused = {item["resource"] for item in report["issues"]
                  if item["code"] == "unused_resource_section"}

    assert ("ResourcePosition" not in unused
          and "ResourcePosition.B" in unused), ("only authored edges make a B-suffixed resource reachable")
    assert ("ResourceCopied" not in unused
          and "ResourceCopied.B" not in unused), ("resource copies keep their authored targets reachable")
    assert ({"ResourceCycleA", "ResourceCycleB", "ResourceSelf"} <= unused), ("self references and unrooted cycles do not make resources used")


def test_file_classification_and_overrides():
    with tempfile.TemporaryDirectory() as tmp:
        ini = os.path.join(tmp, "mod.ini")
        _write(ini, "[TextureOverrideComponent01]\nib = ResourceIB\n[ResourceIB]\nfilename = active.buf\n")
        _write(os.path.join(tmp, "DISABLED-old.ini"),
               "[ResourceOld]\nfilename = inactive.dds\n")
        _write(os.path.join(tmp, "active.buf"), b"x", binary=True)
        _write(os.path.join(tmp, "inactive.dds"), b"x", binary=True)
        _write(os.path.join(tmp, "viewer.png"), b"x", binary=True)
        _write(os.path.join(tmp, "orphan.bmp"), b"x", binary=True)
        _write(os.path.join(tmp, "active-20260901152230.dds"), b"x", binary=True)
        with open(os.path.join(tmp, ".mod_viewer.json"), "w", encoding="utf-8") as fh:
            json.dump({"textures": {"Component01::whole": {
                "tex_key": "viewer.png", "label": "viewer", "manual": True,
            }}}, fh)

        staged = (
            "[TextureOverrideComponent01]\nif $x == 1\nib = ResourceIB\n"
            "[ResourceIB]\nfilename = active.buf\n")
        report = analyze_mod(tmp, overrides={ini: staged})

    assert (report["files"] == {"unreferenced": 2, "inactive_only": 1,
                              "viewer_only": 1, "referenced": 1}), (f"active, inactive-only, viewer-only and unused assets classify separately ({report['files']})")
    assert ("malformed_condition_nesting" in _codes(report)), ("staged in-memory INI text is analyzed instead of stale disk text")


def test_zip_health_counts_deep_disabled_assets_as_inactive(tmp_path):
    archive_path = tmp_path / "health.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            "Export/active.ini",
            "[TextureOverrideComponent01]\ndrawindexed = 3, 0, 0\n")
        archive.writestr(
            "Export/variants/DISABLED-old.ini",
            "[ResourceOld]\nfilename = inactive.dds\n")
        archive.writestr("Export/variants/inactive.dds", b"inactive")

    source = ZipModSource(archive_path)
    report = analyze_mod(str(archive_path), source=source)

    assert report["files"]["inactive_only"] == 1
    assert report["files"]["unreferenced"] == 0


def test_unsafe_paths_and_namespaced_resources():
    with tempfile.TemporaryDirectory() as tmp:
        ini = os.path.join(tmp, "mod.ini")
        _write(ini, (
            "[TextureOverrideComponent01]\n"
            "ib = ResourceUnsafe\n"
            "vb0 = Resource\\Framework\\Position\n"
            "[ResourceUnsafe]\n"
            "filename = ..\\..\\escape.buf\n"))
        report = analyze_mod(tmp)
        codes = _codes(report)

    assert ("unsafe_resource_path" in codes), ("resource path beyond the loader's allowed escape depth is an error")
    namespaced_missing = [item for item in report["issues"]
                          if item["code"] == "missing_resource_section"
                          and "Framework" in item["message"]]
    assert (not namespaced_missing), ("namespaced framework resources are not guessed to be missing")


def test_drawindexed_viewer_limitation_does_not_label_valid_auto_as_unsupported():
    with tempfile.TemporaryDirectory() as tmp:
        _write(os.path.join(tmp, "mod.ini"), (
            "[TextureOverrideComponent01]\n"
            "drawindexed = 3, 0, -4\n"
            "drawindexed = auto\n"
            "drawindexed = AUTO\n"
            "drawindexed = $count, $start, 0\n"))
        report = analyze_mod(tmp)

    issues = [item for item in report["issues"]
              if item["code"] == "unsupported_drawindexed_arguments"]
    assert [item["line"] for item in issues] == [5]
    assert [item["arguments"] for item in issues] == ["$count, $start, 0"]
    assert issues[0]["category"] == "viewer"
    assert issues[0]["severity"] == "warning"
    assert "viewer" in issues[0]["message"].lower()




def test_health_survives_geometry_failure():
    with tempfile.TemporaryDirectory() as tmp:
        _write(os.path.join(tmp, "mod.ini"), "[Present]\nendif\n")
        result = mod_loader.load_mod(tmp)

    assert ("error" in result and "health" in result), ("geometry failure still returns the health report")
    assert ("malformed_condition_nesting" in _codes(result["health"])), ("failure-path health report retains INI findings")


def test_section_semantics_and_staged_findings(tmp_path):
    ini = tmp_path / "mod.ini"
    _write(ini, "[Present]\n")
    staged = (
        "namespace = Demo\ncondition = 1\nhash = 12345678\n"
        "[TextureOverrideComponent01]\nhash = 12345678\nps-t0 = ResourceA\n"
        "ps-t0 = ResourceB\n[textureoverridecomponent01]\nhash = abcdef12\n"
        "[TextureOverideTypo]\n[ResourceComponent01]\nfilename component01.buf\n"
        "stride = 4\nstride = 8\n[Include]\ninclude = a.ini\n"
        "include = b.ini\n[KeyMany]\nkey = no_ctrl no_shift no_alt ;\n"
        "key = ctrl F1\nback = F2\nback = F3\n"
        "[KeyEmpty]\n[CommandListActions]\nif $x == 1\n"
        "run = ResourceComponent01\nrun = CommandListMissing\nendif\n"
        "[ShaderOverrideBad]\nhash = xyz\n"
        "[TextureOverrideFuzzy]\nmatch_width = 128\n"
    )
    report = analyze_mod(str(tmp_path), overrides={str(ini): staged})
    by_code = {}
    for issue in report["issues"]:
        by_code.setdefault(issue["code"], []).append(issue)

    assert len(by_code["duplicate_section"]) == 1
    assert by_code["duplicate_section"][0]["first_line"] == 4
    assert len(by_code["unknown_section"]) == 1
    assert len(by_code["statement_outside_section"]) == 1
    assert len(by_code["malformed_regular_statement"]) == 1
    assert len(by_code["duplicate_section_key"]) == 1
    assert by_code["duplicate_section_key"][0]["key"] == "stride"
    assert len(by_code["missing_key_binding"]) == 1
    assert "invalid_key_binding" not in by_code
    assert len(by_code["invalid_run_target"]) == 1
    assert [issue["target"] for issue in by_code["missing_local_run_target"]] == ["CommandListMissing"]
    assert len(by_code["invalid_hash"]) == 1
    assert not [issue for issue in by_code.get("missing_override_hash", [])
                if issue["section"] == "TextureOverrideFuzzy"]


def test_variable_assignments_resolve_namespace_and_local_scope(tmp_path):
    _write(tmp_path / "globals.ini", (
        "namespace = A\n[Constants]\nglobal persist $Shared\n"
        "global $Uninitialized\n"
    ))
    _write(tmp_path / "actions.ini", (
        "namespace = A\n[CommandListFirst]\n$early = 0\n"
        "local $early\n$shared = 1\n$Uninitialized = 2\n"
        "local $temp\n$temp = 2\n$missing = 3\n"
        "$\\Framework\\external = 4\n"
        "if $shared\nlocal $nested\n$nested = 1\nendif\n"
        "$nested = 2\n[CommandListSecond]\n$temp = 5\n"
    ))
    _write(tmp_path / "other.ini", (
        "namespace = B\n[CommandListOther]\n$shared = 1\n"
        "global $fake\n$fake = 2\n"
    ))
    report = analyze_mod(str(tmp_path))
    assert [(issue["section"], issue["variable"]) for issue in report["issues"]
            if issue["code"] == "undeclared_variable"] == [
                ("CommandListFirst", "$early"),
                ("CommandListFirst", "$missing"),
                ("CommandListFirst", "$nested"),
                ("CommandListSecond", "$temp"),
                ("CommandListOther", "$shared"),
                ("CommandListOther", "$fake"),
            ]


def test_multi_ini_global_and_run_lookup_keeps_unnamespaced_siblings_isolated(tmp_path):
    _write(tmp_path / "global.ini", (
        "[Constants]\nglobal $fallback = 0\n"
        "[CommandListGlobal]\n[CustomShaderGlobal]\n"
    ))
    _write(tmp_path / "a.ini", (
        "namespace = Demo\n[Constants]\nglobal $shared = 0\n"
        "[CommandListScoped]\n[CustomShaderScoped]\n"
    ))
    _write(tmp_path / "b.ini", (
        "namespace = Demo\n[CommandListConsumer]\n"
        "$shared = 1\n$fallback = 2\n"
        "run = CommandListScoped\nrun = CommandListGlobal\n"
        "run = CustomShaderScoped\nrun = CustomShaderGlobal\n"
    ))
    _write(tmp_path / "isolated.ini", (
        "[CommandListIsolated]\n$fallback = 1\n"
        "run = CommandListGlobal\n"
    ))
    _write(tmp_path / "other.ini", (
        "namespace = Other\n[CommandListOther]\n"
        "$shared = 1\nrun = CommandListScoped\n"
    ))
    report = analyze_mod(str(tmp_path))
    assert [(issue["ini"], issue["variable"]) for issue in report["issues"]
            if issue["code"] == "undeclared_variable"] == [
                ("isolated.ini", "$fallback"),
                ("other.ini", "$shared"),
            ]
    assert [(issue["ini"], issue["target"]) for issue in report["issues"]
            if issue["code"] == "missing_local_run_target"] == [
                ("isolated.ini", "CommandListGlobal"),
                ("other.ini", "CommandListScoped"),
            ]


def test_namespaced_duplicate_global_section_is_not_assumed_ignored(tmp_path):
    _write(tmp_path / "mod.ini", (
        "namespace = Demo\n[Present]\nrun = CommandListA\n"
        "[Present]\nrun = CommandListB\n"
        "[TextureOverrideA]\nhash = 1\n"
        "[textureoverridea]\nhash = 2\n"
    ))
    report = analyze_mod(str(tmp_path))
    assert [issue["section"] for issue in report["issues"]
            if issue["code"] == "duplicate_section"] == ["textureoverridea"]


def test_ambiguous_vertex_streams_are_reported_when_geometry_is_dropped(tmp_path):
    from app.mods.analysis import analyze_mod_inis

    # Two Position files share the drawn vertex count and nothing guards
    # them as alternatives: the draw's pairing is not provable.
    _write(tmp_path / "mod.ini", """
[TextureOverrideVertexA]
hash = aaaaaaaa
vb0 = ResourcePositionOne
vb1 = ResourceTexcoord

[TextureOverrideVertexB]
hash = cccccccc
vb0 = ResourcePositionTwo

[TextureOverrideDraw]
hash = bbbbbbbb
handling = skip
ib = ResourceIndex
drawindexed = 3, 0, 0

[ResourcePositionOne]
stride = 40
filename = one.buf
[ResourcePositionTwo]
stride = 40
filename = two.buf
[ResourceTexcoord]
stride = 20
filename = texcoord.buf
[ResourceIndex]
format = DXGI_FORMAT_R32_UINT
filename = index.buf
""")
    for name, size in (("one.buf", 3 * 40), ("two.buf", 3 * 40),
                       ("texcoord.buf", 3 * 20)):
        _write(tmp_path / name, bytes(size), binary=True)
    _write(tmp_path / "index.buf", b"".join(
        value.to_bytes(4, "little") for value in (0, 1, 2)), binary=True)

    # The draw is dropped, and the load failure's own report explains why.
    result = mod_loader.load_mod(str(tmp_path))
    assert "error" in result
    issues = [item for item in result["health"]["issues"]
              if item["code"] == "ambiguous_vertex_streams"]
    assert len(issues) == 1
    issue = issues[0]
    assert (issue["severity"], issue["category"], issue["ini"], issue["section"]) == (
        "warning", "resources", "mod.ini", "TextureOverrideDraw")
    assert issue["line"] > 0
    assert issue["vertex_count"] == 3
    assert issue["position_resources"] == ["ResourcePositionOne", "ResourcePositionTwo"]
    assert issue["texcoord_resources"] == ["ResourceTexcoord"]

    # Lazy diagnostics get the same finding from the shared analysis.
    parsed = analyze_mod_inis([str(tmp_path / "mod.ini")], str(tmp_path))
    report = analyze_mod(str(tmp_path), draw_diagnostics=parsed.draw_diagnostics)
    assert _codes(report).count("ambiguous_vertex_streams") == 1
    assert "ambiguous_vertex_streams" not in _codes(analyze_mod(str(tmp_path)))
