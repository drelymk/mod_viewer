"""Compare static and simulated toggle discovery over local mod folders.

Local comparison tool; it is not run in CI.

    python tools/compare_toggle_discovery.py ROOT [ROOT...] [--limit N] [--verbose]

Each mod folder is analyzed twice, once per toggle discovery module, and the
panel-visible toggles of both results are compared. Timing totals show the
overhead of the simulated module.
"""

import argparse
import math
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from app.mods import analysis as mod_analysis  # noqa: E402
from app.mods import loader  # noqa: E402
from app.mods.controls import build_toggle_panel  # noqa: E402

from core.ini.simulation import discovery  # noqa: E402

OLD_MODULE = "static_patterns"
NEW_MODULE = "xxmi_simulation"


def is_mod_folder(filenames):
    """True when the folder directly holds an INI that is not DISABLED."""
    return any(
        name.casefold().endswith(".ini") and not name.casefold().startswith("disabled")
        for name in filenames
    )


def find_mod_folders(roots):
    """Return every folder that directly holds an active INI, sorted.

    Nested variant folders under a folder with its own INI (an AllInOne master)
    are separate mods, so the walk keeps descending."""
    found = []
    for root in roots:
        for current, dirnames, filenames in os.walk(root):
            dirnames.sort()
            if is_mod_folder(filenames):
                found.append(current)
    return sorted(set(found))


def _scalar(value):
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        return text


def _ini_path(key, info):
    path = info.get("ini_path")
    if path:
        return str(path)
    return key.rsplit("::", 1)[0] if "::" in key else ""


def toggle_rows(parsed):
    """Panel-visible toggles keyed by (INI identity, section), with aligned values."""
    panel = build_toggle_panel(
        parsed.toggles,
        parsed.defaults,
        mod_analysis._gating_vars_from_groups(parsed.groups),
        state_rules=parsed.state_rules,
    )
    rows = {}
    for key in panel:
        info = parsed.toggles[key]
        section = info["section"]
        variables = info["vars"]
        ini = _ini_path(key, info)
        names = sorted(variables, key=lambda name: str(name).casefold())
        columns = [list(variables[name]) for name in names]
        count = max((len(column) for column in columns), default=0)
        positions = [
            tuple(
                _scalar(column[index]) if index < len(column) else None
                for column in columns
            )
            for index in range(count)
        ]
        rows[(os.path.normcase(ini), section.casefold())] = {
            "ini": os.path.basename(ini),
            "section": section,
            "vars": {name: list(variables[name]) for name in names},
            "positions": positions,
        }
    return rows


def _describe(row):
    return (
        "{"
        + ", ".join(f"{name}={values}" for name, values in row["vars"].items())
        + "}"
    )


def compare_rows(old_rows, new_rows):
    """Return (Counter of toggle outcomes, printable difference lines)."""
    counts = Counter()
    lines = []
    for identity in sorted(set(old_rows) | set(new_rows)):
        old = old_rows.get(identity)
        new = new_rows.get(identity)
        if old and new:
            if old["vars"].keys() == new["vars"].keys() and discovery._rotations_equal(
                old["positions"], new["positions"]
            ):
                counts["match"] += 1
                continue
            counts["differ"] += 1
            lines.append(
                f"DIFF {old['ini']} [{old['section']}] "
                f"old={_describe(old)} new={_describe(new)}"
            )
        elif old:
            counts["old_only"] += 1
            lines.append(
                f"OLD-ONLY {old['ini']} [{old['section']}] old={_describe(old)}"
            )
        else:
            counts["new_only"] += 1
            lines.append(
                f"NEW-ONLY {new['ini']} [{new['section']}] new={_describe(new)}"
            )
    return counts, lines


def _timed_analysis(snapshot, module_id):
    start = time.perf_counter()
    parsed = mod_analysis.analyze_mod_inis(snapshot, toggle_discovery_id=module_id)
    return parsed, time.perf_counter() - start


def percentile(values, pct):
    """Nearest-rank percentile; 0.0 for no values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[rank]


def _measure(snapshot):
    # Measure the simulator directly. Subtracting whole analysis times includes
    # cache effects and changes in the number of draws and gates discovered.
    simulate = discovery.simulate_keys
    elapsed = 0.0

    def timed_simulation(*args, **kwargs):
        nonlocal elapsed
        start = time.perf_counter()
        result = simulate(*args, **kwargs)
        elapsed += time.perf_counter() - start
        return result

    old, baseline = _timed_analysis(snapshot, OLD_MODULE)
    with patch.object(discovery, "simulate_keys", timed_simulation):
        new, duration = _timed_analysis(snapshot, NEW_MODULE)
    counts, lines = compare_rows(toggle_rows(old), toggle_rows(new))
    return baseline, duration, elapsed, counts, lines


def _compare_folder(folder):
    try:
        snapshot = loader._resolve_context(folder).ini
        result = _measure(snapshot)
        if result[2] > result[0]:
            # Confirm outliers with the median ratio of three paired runs.
            result = sorted(
                [result, _measure(snapshot), _measure(snapshot)],
                key=lambda item: item[2] / item[0],
            )[1]
        return result
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _results(folders, jobs):
    if jobs == 1:
        yield from map(_compare_folder, folders)
    else:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            yield from pool.map(_compare_folder, folders)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("roots", nargs="+", help="directories to scan for mod folders")
    parser.add_argument(
        "--limit", type=int, default=0, help="analyze at most N mod folders (0 = all)"
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print every folder, not only folders with differences",
    )
    parser.add_argument("--jobs", type=int, default=1, help="parallel worker processes")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be positive")

    folders = find_mod_folders(args.roots)
    if args.limit > 0:
        folders = folders[: args.limit]

    totals = Counter()
    failures = 0
    static_total = simulation_total = 0.0
    overheads = []
    worst = None  # (ratio, folder)
    for folder, result in zip(folders, _results(folders, args.jobs)):
        if isinstance(result, str):
            failures += 1
            print(f"FAIL {folder}: {result}")
            continue
        old_time, new_time, elapsed, counts, lines = result
        totals.update(counts)
        static_total += old_time
        simulation_total += new_time
        overhead = elapsed
        overheads.append(overhead)
        if old_time > 0:
            ratio = overhead / old_time
            if worst is None or ratio > worst[0]:
                worst = (ratio, folder)
        if args.verbose or lines or elapsed > old_time:
            print(
                f"{folder}: static={old_time:.3f}s simulation={new_time:.3f}s "
                f"simulator={elapsed:.6f}s match={counts['match']} differ={counts['differ']} "
                f"old_only={counts['old_only']} new_only={counts['new_only']}"
            )
            for line in lines:
                print("  " + line)

    overhead_total = sum(overheads)
    percent = (overhead_total / static_total * 100) if static_total > 0 else 0.0
    print(f"folders: analyzed={len(folders) - failures} failures={failures}")
    print(
        f"toggles: match={totals['match']} differ={totals['differ']} "
        f"old_only={totals['old_only']} new_only={totals['new_only']}"
    )
    print(f"static total: {static_total:.3f}s")
    print(f"simulation total: {simulation_total:.3f}s")
    print(f"simulator total: {overhead_total:.3f}s ({percent:.1f}%)")
    print(
        "simulator per folder: "
        f"p50={percentile(overheads, 50):.3f}s "
        f"p95={percentile(overheads, 95):.3f}s "
        f"p99={percentile(overheads, 99):.3f}s "
        f"max={max(overheads, default=0.0):.3f}s"
    )
    if worst is not None:
        print(f"largest simulator/static ratio: {worst[0]:.2f} at {worst[1]}")
    return int(bool(failures or percent > 25 or (worst and worst[0] > 1)))


if __name__ == "__main__":
    sys.exit(main())
