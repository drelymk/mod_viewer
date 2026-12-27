"""First-use vertex order is also the skinning source map."""

from core.geometry.migoto_dump import pack_indices
from .models import AssetLoadError


def compact(positions, normals, uvs, indices, vertex_count, error):
    unique = []
    mapping = {}
    valid_indices = []
    for offset in range(0, len(indices), 3):
        triangle = indices[offset:offset + 3]
        if len(triangle) != 3 or any(not 0 <= item < vertex_count for item in triangle):
            continue
        for item in triangle:
            if item not in mapping:
                mapping[item] = len(unique)
                unique.append(item)
        valid_indices.extend(mapping[item] for item in triangle)
    if not valid_indices:
        raise AssetLoadError(error)

    def select(data, width):
        if data is None:
            return None
        result = bytearray(len(unique) * width * 4)
        for new, old in enumerate(unique):
            begin = old * width * 4
            end = begin + width * 4
            if end > len(data):
                return None
            result[new * width * 4:(new + 1) * width * 4] = data[begin:end]
        return bytes(result)

    return (select(positions, 3), select(normals, 3), select(uvs, 2),
            pack_indices(valid_indices), tuple(unique))
