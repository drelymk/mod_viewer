"""Texture evidence precedence regressions."""

from core.ini import draw_scan
from core.ini.texture_roles import _effective_role_assignments


def test_null_writes_use_live_slot_roles_without_intermediate_snapshots(monkeypatch):
    snapshots = []
    snapshot = draw_scan._slot_snapshot

    def counted(*args):
        bindings = snapshot(*args)
        snapshots.append(len(bindings))
        return bindings

    monkeypatch.setattr(draw_scan, "_slot_snapshot", counted)
    monkeypatch.setattr(draw_scan, "_collect_legacy_scope_roles", lambda *_: {
        "resourcea": "diffuse", "resourceb": "normal",
    })
    info = draw_scan._scan_sections_for_draws({
        "CommandListTest": [
            "ps-t0 = ResourceA", "ps-t1 = ResourceB", "ps-t0 = null",
            "if $mode == 1", "ps-t0 = ResourceB", "endif", "ps-t0 = null",
            "ps-t0 = ResourceC", "ps-t0 = null",
        ],
    }, gating_vars={"mode"})["CommandListTest"]

    assert snapshots == [3]
    assert [item["res"] for item in info["diffuse_history_at_end"]] == ["ResourceA", "null"]
    assert [item["res"] for item in info["aux_maps_at_end"]["normal"]["history"]] == [
        "ResourceB", "ResourceB",
    ]


def test_semantic_texture_evidence_subtracts_its_covered_condition():
    mode_one = [[{"var": "mode", "value": 1, "negate": False}]]
    resolved = _effective_role_assignments([
        {"res": "Semantic", "cond": mode_one, "source": "semantic"},
        {"res": "Legacy", "cond": [], "source": "legacy_slot"},
    ])

    assert [(item["res"], item["cond"]) for item in resolved] == [
        ("Semantic", mode_one),
        ("Legacy", [[
            {"var": "mode", "value": 1, "negate": True},
        ]]),
    ]


def test_large_texture_history_preserves_order_with_bounded_evidence_reads():
    reads = 0

    class Assignment(dict):
        def get(self, key, default=None):
            nonlocal reads
            if key == "source":
                reads += 1
            return super().get(key, default)

    assignments = [Assignment(
        res=f"ResourceVariant{index % 2}", source="semantic", cond=[],
    ) for index in range(32)]

    resolved = _effective_role_assignments(assignments)

    assert resolved == assignments
    assert reads <= len(assignments) * 8
