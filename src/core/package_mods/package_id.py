"""Unreal package ids: the CityHash64 of a lowercase UTF-16 package name.

IoStore containers identify a package by this id; the directory index only
labels it. A label that disagrees with the id is therefore unproven.
"""

import struct

_MASK = (1 << 64) - 1
_K0 = 0xC3A5C85C97CB3127
_K1 = 0xB492B66FBE98F273
_K2 = 0x9AE16A3B2F90404F
_MUL = 0x9DDFEA08EB382D69


def _fetch64(data, offset):
    return struct.unpack_from("<Q", data, offset)[0]


def _fetch32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _rotate(value, shift):
    return ((value >> shift) | (value << (64 - shift))) & _MASK if shift else value


def _shift_mix(value):
    return value ^ (value >> 47)


def _bswap(value):
    return int.from_bytes(value.to_bytes(8, "little"), "big")


def _hash16_mul(u, v, mul):
    a = ((u ^ v) * mul) & _MASK
    a ^= a >> 47
    b = ((v ^ a) * mul) & _MASK
    b ^= b >> 47
    return (b * mul) & _MASK


def _hash16(u, v):
    return _hash16_mul(u, v, _MUL)


def _hash_0_to_16(data):
    size = len(data)
    if size >= 8:
        mul = (_K2 + size * 2) & _MASK
        a = (_fetch64(data, 0) + _K2) & _MASK
        b = _fetch64(data, size - 8)
        c = (_rotate(b, 37) * mul + a) & _MASK
        d = ((_rotate(a, 25) + b) * mul) & _MASK
        return _hash16_mul(c, d, mul)
    if size >= 4:
        mul = (_K2 + size * 2) & _MASK
        a = _fetch32(data, 0)
        return _hash16_mul((size + (a << 3)) & _MASK, _fetch32(data, size - 4), mul)
    if size:
        y = data[0] + (data[size >> 1] << 8)
        z = size + (data[size - 1] << 2)
        return (_shift_mix((y * _K2) & _MASK ^ (z * _K0) & _MASK) * _K2) & _MASK
    return _K2


def _hash_17_to_32(data):
    size = len(data)
    mul = (_K2 + size * 2) & _MASK
    a = (_fetch64(data, 0) * _K1) & _MASK
    b = _fetch64(data, 8)
    c = (_fetch64(data, size - 8) * mul) & _MASK
    d = (_fetch64(data, size - 16) * _K2) & _MASK
    return _hash16_mul((_rotate((a + b) & _MASK, 43) + _rotate(c, 30) + d) & _MASK,
                       (a + _rotate((b + _K2) & _MASK, 18) + c) & _MASK, mul)


def _weak(w, x, y, z, a, b):
    a = (a + w) & _MASK
    b = _rotate((b + a + z) & _MASK, 21)
    c = a
    a = (a + x + y) & _MASK
    b = (b + _rotate(a, 44)) & _MASK
    return (a + z) & _MASK, (b + c) & _MASK


def _weak_at(data, offset, a, b):
    return _weak(_fetch64(data, offset), _fetch64(data, offset + 8), _fetch64(data, offset + 16),
                 _fetch64(data, offset + 24), a, b)


def _hash_33_to_64(data):
    size = len(data)
    mul = (_K2 + size * 2) & _MASK
    a = (_fetch64(data, 0) * _K2) & _MASK
    b = _fetch64(data, 8)
    c = _fetch64(data, size - 24)
    d = _fetch64(data, size - 32)
    e = (_fetch64(data, 16) * _K2) & _MASK
    f = (_fetch64(data, 24) * 9) & _MASK
    g = _fetch64(data, size - 8)
    h = (_fetch64(data, size - 16) * mul) & _MASK
    u = (_rotate((a + g) & _MASK, 43) + (_rotate(b, 30) + c) * 9) & _MASK
    v = ((((a + g) & _MASK) ^ d) + f + 1) & _MASK
    w = (_bswap(((u + v) * mul) & _MASK) + h) & _MASK
    x = (_rotate((e + f) & _MASK, 42) + c) & _MASK
    y = ((_bswap(((v + w) * mul) & _MASK) + g) * mul) & _MASK
    z = (e + f + c) & _MASK
    a = (_bswap(((x + z) * mul + y) & _MASK) + b) & _MASK
    b = (_shift_mix(((z + a) * mul + d + h) & _MASK) * mul) & _MASK
    return (b + x) & _MASK


def city_hash64(data):
    """CityHash64 (version 1.1) of ``data`` as an unsigned 64-bit integer."""
    size = len(data)
    if size <= 16:
        return _hash_0_to_16(data)
    if size <= 32:
        return _hash_17_to_32(data)
    if size <= 64:
        return _hash_33_to_64(data)
    x = _fetch64(data, size - 40)
    y = (_fetch64(data, size - 16) + _fetch64(data, size - 56)) & _MASK
    z = _hash16((_fetch64(data, size - 48) + size) & _MASK, _fetch64(data, size - 24))
    v = _weak_at(data, size - 64, size, z)
    w = _weak_at(data, size - 32, (y + _K1) & _MASK, x)
    x = (x * _K1 + _fetch64(data, 0)) & _MASK
    position, remaining = 0, (size - 1) & ~63
    while remaining:
        x = (_rotate((x + y + v[0] + _fetch64(data, position + 8)) & _MASK, 37) * _K1) & _MASK
        y = (_rotate((y + v[1] + _fetch64(data, position + 48)) & _MASK, 42) * _K1) & _MASK
        x ^= w[1]
        y = (y + v[0] + _fetch64(data, position + 40)) & _MASK
        z = (_rotate((z + w[0]) & _MASK, 33) * _K1) & _MASK
        v = _weak_at(data, position, (v[1] * _K1) & _MASK, (x + w[0]) & _MASK)
        w = _weak_at(data, position + 32, (z + w[1]) & _MASK, (y + _fetch64(data, position + 16)) & _MASK)
        z, x = x, z
        position += 64
        remaining -= 64
    return _hash16((_hash16(v[0], w[0]) + _shift_mix(y) * _K1 + z) & _MASK,
                   (_hash16(v[1], w[1]) + x) & _MASK)


def package_id(name):
    """The id Unreal derives from a package name such as ``/Game/Characters/Example/Mesh``."""
    return city_hash64(name.lower().encode("utf-16-le"))
