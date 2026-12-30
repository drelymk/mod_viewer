"""Check native ZZMI palette order against corresponding rest vertices."""

from collections import Counter, defaultdict

import numpy as np


def _centers(points, ids, weights, wanted):
    result = {}
    for bone in wanted:
        rows = points[((ids == bone) & (weights > 0)).any(axis=1)]
        if len(rows) >= 8:
            result[bone] = rows.mean(axis=0)
    return result


def _close_paths(order, mod, native):
    # A moved region may have no exact vertex matches. Only close an open
    # permutation path when both ends have distinctly corresponding support.
    starts = set(order) - set(order.values())
    ends = set(order.values()) - set(order)
    if not starts:
        return True
    if len(starts) > 16:
        return False
    left = _centers(*mod, ends)
    right = _centers(*native, starts)
    if len(left) != len(ends) or len(right) != len(starts):
        return False
    limit = np.linalg.norm(np.ptp(native[0], axis=0)) * .01
    for bone, point in left.items():
        nearby = [key for key, other in right.items() if np.linalg.norm(point - other) < limit]
        if len(nearby) != 1:
            return False
        order[bone] = nearby[0]
    return set(order) == set(order.values())


def _row(ids, weights):
    return tuple(sorted((round(float(w), 4), int(i)) for i, w in zip(ids, weights) if w > 0))


def _matches(pair, order):
    mod, native = pair
    return sorted((w, order.get(i, i)) for w, i in mod) == list(native)


def checked_palette(mapping, decoded, positions, vertices, reference, blend):
    """Retain native order unless a bijection improves unseen whole weight rows."""
    if not blend or len(vertices) > 100000 or len(blend) != len(reference) // 12 * 32:
        return mapping
    points = np.frombuffer(positions, '<3f')
    captured = np.frombuffer(reference, '<3f')
    ids = np.frombuffer(decoded.indices, '<4I')
    weights = np.frombuffer(decoded.weights, '<4f')
    rows = np.frombuffer(blend, '4f,4I')
    if not len(ids) == len(weights) == len(points) == len(vertices):
        return mapping
    votes = defaultdict(Counter)
    seen = set()
    validation = []
    for index, target in enumerate(vertices):
        if target < 0 or target >= len(rows) or target in seen:
            continue
        delta = points[index] - captured[target]
        if not delta @ delta < 1e-8:
            continue
        seen.add(target)
        mod = _row(ids[index], weights[index])
        native = _row(rows[target][1], rows[target][0])
        if len(seen) % 5 == 0:
            validation.append((mod, native))
            continue
        amounts = [w for w, _ in mod]
        if amounts != [w for w, _ in native]:
            continue
        for (weight, local), (_, original) in zip(mod, native):
            if weight and amounts.count(weight) == 1:
                votes[local][original] += 1

    order = {}
    for local, counts in votes.items():
        target, count = counts.most_common(1)[0]
        if count >= 2 and count >= .95 * counts.total():
            order[local] = target
    if not any(i != j for i, j in order.items()) or len(set(order.values())) != len(order):
        return mapping
    if any(i in votes and i not in order for i in order.values()):
        return mapping
    if not _close_paths(order, (points, ids, weights), (captured, rows['f1'], rows['f0'])):
        return mapping
    if any(str(i) not in mapping for i in order):
        return mapping
    before = sum(mod == native for mod, native in validation)
    after = sum(_matches(pair, order) for pair in validation)
    if after < max(before + 10, .9 * len(validation)):
        return mapping
    return {**mapping, **{str(i): mapping[str(j)] for i, j in order.items()}}
