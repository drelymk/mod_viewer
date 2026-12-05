"""Reference kernels of the merged-skeleton vertex-pool pipeline (comments removed).

``core.ini.pool_skin`` accepts a custom shader only when its text equals one of
these after comments and whitespace are removed. Each kernel is one stage of the
per-frame chain: import a component's bones into a store slot, gather the slots
into the pool, build the component's palette from the pool, skin its exported
vertices. The clear kernel only zeroes a store slot's header.
"""

# Skin: exported 40-byte vertices and weights, palette in, skinned pool out.
SKINNING_TEMPLATE = """
Buffer<float4> Palette : register(t0);
ByteAddressBuffer Position : register(t1);
ByteAddressBuffer Blend : register(t2);
Buffer<uint4> Params : register(t3);
Buffer<uint4> Choice : register(t4);
Texture1D<float4> IniParams : register(t120);
RWByteAddressBuffer Skinned : register(u0);
RWByteAddressBuffer Previous : register(u1);
float4 LoadWeights(uint address, uint format)
{
    if (format == 1)
        return asfloat(Blend.Load4(address));
    if (format == 2)
    {
        uint2 halves = Blend.Load2(address);
        return float4(f16tof32(halves.x), f16tof32(halves.x >> 16), f16tof32(halves.y), f16tof32(halves.y >> 16));
    }
    if (format == 3)
    {
        uint2 halves = Blend.Load2(address);
        return float4(halves.x & 0xFFFF, halves.x >> 16, halves.y & 0xFFFF, halves.y >> 16) / 65535.0;
    }
    uint bytes = Blend.Load(address);
    return float4(bytes & 0xFF, (bytes >> 8) & 0xFF, (bytes >> 16) & 0xFF, bytes >> 24) / 255.0;
}
float4 BlendedRow(uint4 bones, float4 weights, uint row)
{
    float4 value = weights.y * Palette[bones.y + row];
    value = weights.x * Palette[bones.x + row] + value;
    value = weights.z * Palette[bones.z + row] + value;
    return weights.w * Palette[bones.w + row] + value;
}
[numthreads(64, 1, 1)]
void main(uint3 thread_id : SV_DispatchThreadID)
{
    uint4 params = Params[0];
    uint vertex = thread_id.x;
    if (vertex >= params.x)
        return;
    uint target = vertex * 40;
    uint validity = params.x * 40;
    float4 ini = IniParams.Load(int2(0, 0));
    bool found = Choice[0].x != 0;
    if (vertex == 0)
        Skinned.Store2(validity, uint2(found ? 1 : 0, asuint(ini.z)));
    if (!found)
    {
        Skinned.Store4(target, uint4(0, 0, 0, 0));
        Skinned.Store4(target + 16, uint4(0, 0, 0, 0));
        Skinned.Store2(target + 32, uint2(0, 0));
        return;
    }
    uint source = vertex * 40;
    float4 homogeneous = float4(asfloat(Position.Load3(source)), 1.0);
    float3 normal = asfloat(Position.Load3(source + 12));
    float4 tangent = asfloat(Position.Load4(source + 24));
    uint blend = vertex * params.y;
    uint index_address = blend + (params.w & 0xFFFF);
    float4 row0, row1, row2;
    if (params.w & 0x10000)
    {
        uint bone = Blend.Load(index_address) * 3;
        row0 = Palette[bone + 0];
        row1 = Palette[bone + 1];
        row2 = Palette[bone + 2];
    }
    else
    {
        uint4 bones = Blend.Load4(index_address) * 3;
        float4 weights = LoadWeights(blend + (params.z & 0xFFFF), params.z >> 16);
        row0 = BlendedRow(bones, weights, 0);
        row1 = BlendedRow(bones, weights, 1);
        row2 = BlendedRow(bones, weights, 2);
    }
    float3 position = float3(dot(homogeneous, row0), dot(homogeneous, row1), dot(homogeneous, row2));
    float3 skinned_normal = float3(dot(normal, row0.xyz), dot(normal, row1.xyz), dot(normal, row2.xyz));
    float3 skinned_tangent = float3(dot(tangent.xyz, row0.xyz), dot(tangent.xyz, row1.xyz),
                                    dot(tangent.xyz, row2.xyz));
    uint4 now0 = uint4(asuint(position), asuint(skinned_normal.x));
    uint4 now1 = uint4(asuint(skinned_normal.yz), asuint(skinned_tangent.xy));
    uint2 now2 = uint2(asuint(skinned_tangent.z), asuint(tangent.w));
    Skinned.Store4(target, now0);
    Skinned.Store4(target + 16, now1);
    Skinned.Store2(target + 32, now2);
    if (ini.w != 0 && any(Previous.Load2(validity) != uint2(1, asuint(ini.w))))
    {
        Previous.Store4(target, now0);
        Previous.Store4(target + 16, now1);
        Previous.Store2(target + 32, now2);
    }
}
"""

# Import: one component's native palette into a store slot.
IMPORT_TEMPLATE = """
tbuffer ComponentBones : register(t0)
{
    float4 ComponentBoneRows[3072];
};
Buffer<uint4> Components : register(t1);
Buffer<uint4> Params : register(t2);
Texture1D<float4> IniParams : register(t120);
RWBuffer<float4> Store : register(u0);
[numthreads(64, 1, 1)]
void main(uint3 thread_id : SV_DispatchThreadID)
{
    uint4 params = Params[0];
    float4 ini = IniParams.Load(int2(0, 0));
    uint slot = (uint)ini.x;
    uint table = (uint)ini.z;
    if (slot >= params.z || table >= params.y)
        return;
    uint base = slot * params.w;
    uint4 component = Components[table * 2];
    uint bone = thread_id.x;
    if (bone == 0)
        Store[base] = float4(table, ini.y, 1, 0);
    if (bone >= component.y)
        return;
    uint src = bone * 3;
    uint dst = base + 1 + bone * 3;
    Store[dst + 0] = ComponentBoneRows[src + 0];
    Store[dst + 1] = ComponentBoneRows[src + 1];
    Store[dst + 2] = ComponentBoneRows[src + 2];
}
"""

# Gather: store slots into the bone pool, component by component.
GATHER_TEMPLATE = """
Buffer<float4> Store : register(t0);
Buffer<uint4> Components : register(t1);
Buffer<uint4> Params : register(t2);
Buffer<uint4> Choice : register(t3);
RWBuffer<float4> Pool : register(u0);
[numthreads(64, 1, 1)]
void main(uint3 thread_id : SV_DispatchThreadID)
{
    uint4 params = Params[0];
    uint bone = thread_id.x;
    [loop]
    for (uint k = 0; k < params.y; ++k)
    {
        uint4 entry = Components[k * 2];
        if (bone < entry.x || bone >= entry.x + entry.y)
            continue;
        uint4 choice = Choice[1 + k];
        float4 r0 = float4(0, 0, 0, 0);
        float4 r1 = float4(0, 0, 0, 0);
        float4 r2 = float4(0, 0, 0, 0);
        if (choice.y != 0)
        {
            uint base = choice.x * params.w + 1 + (bone - entry.x) * 3;
            r0 = Store[base + 0];
            r1 = Store[base + 1];
            r2 = Store[base + 2];
        }
        Pool[bone * 3 + 0] = r0;
        Pool[bone * 3 + 1] = r1;
        Pool[bone * 3 + 2] = r2;
        return;
    }
}
"""

# Palette: pool bones in the drawn component's space.
PALETTE_TEMPLATE = """
Buffer<float4> Pool : register(t0);
Buffer<uint4> Components : register(t1);
Buffer<uint4> Params : register(t2);
RWBuffer<float4> Palette : register(u0);
struct Affine
{
    float4 r0;
    float4 r1;
    float4 r2;
};
Affine Identity()
{
    Affine m;
    m.r0 = float4(1, 0, 0, 0);
    m.r1 = float4(0, 1, 0, 0);
    m.r2 = float4(0, 0, 1, 0);
    return m;
}
Affine LoadSlot(uint slot)
{
    Affine m;
    m.r0 = Pool[slot * 3 + 0];
    m.r1 = Pool[slot * 3 + 1];
    m.r2 = Pool[slot * 3 + 2];
    return m;
}
float4 MulRow(float4 row, Affine b)
{
    return row.x * b.r0 + row.y * b.r1 + row.z * b.r2 + float4(0, 0, 0, row.w);
}
Affine Mul(Affine a, Affine b)
{
    Affine m;
    m.r0 = MulRow(a.r0, b);
    m.r1 = MulRow(a.r1, b);
    m.r2 = MulRow(a.r2, b);
    return m;
}
Affine Inverse(Affine m)
{
    float3 a = m.r0.xyz;
    float3 b = m.r1.xyz;
    float3 c = m.r2.xyz;
    float3 c0 = cross(b, c);
    float3 c1 = cross(c, a);
    float3 c2 = cross(a, b);
    float det = dot(a, c0);
    Affine r = Identity();
    if (abs(det) >= 1e-20)
    {
        float inv_det = 1.0 / det;
        float3 i0 = float3(c0.x, c1.x, c2.x) * inv_det;
        float3 i1 = float3(c0.y, c1.y, c2.y) * inv_det;
        float3 i2 = float3(c0.z, c1.z, c2.z) * inv_det;
        float3 t = float3(m.r0.w, m.r1.w, m.r2.w);
        r.r0 = float4(i0, -dot(i0, t));
        r.r1 = float4(i1, -dot(i1, t));
        r.r2 = float4(i2, -dot(i2, t));
    }
    return r;
}
Affine ToRoot(uint k)
{
    Affine acc = Identity();
    [loop]
    for (uint step = 0; step < 32; ++step)
    {
        uint4 entry = Components[k * 2 + 0];
        if (entry.z == k)
            break;
        uint4 anchor = Components[k * 2 + 1];
        Affine edge = Mul(LoadSlot(anchor.x), Inverse(LoadSlot(anchor.y)));
        acc = Mul(edge, acc);
        k = entry.z;
    }
    return acc;
}
[numthreads(64, 1, 1)]
void main(uint3 thread_id : SV_DispatchThreadID)
{
    uint4 params = Params[0];
    uint slot = thread_id.x;
    if (slot >= params.z)
        return;
    uint owner = params.y;
    [loop]
    for (uint k = 0; k < params.y; ++k)
    {
        uint4 entry = Components[k * 2 + 0];
        if (slot >= entry.x && slot < entry.x + entry.y)
        {
            owner = k;
            break;
        }
    }
    Affine bone = LoadSlot(slot);
    if (owner != params.x && owner < params.y)
    {
        Affine to_self = Mul(Inverse(ToRoot(params.x)), ToRoot(owner));
        bone = Mul(to_self, bone);
    }
    Palette[slot * 3 + 0] = bone.r0;
    Palette[slot * 3 + 1] = bone.r1;
    Palette[slot * 3 + 2] = bone.r2;
}
"""

# Clear: a store slot's header is zeroed.
CLEAR_TEMPLATE = """
Buffer<uint4> Params : register(t0);
Texture1D<float4> IniParams : register(t120);
RWBuffer<float4> Store : register(u0);
RWBuffer<float4> Records : register(u1);
RWBuffer<float4> Owners : register(u2);
[numthreads(32, 1, 1)]
void main(uint3 thread_id : SV_DispatchThreadID)
{
    uint4 params = Params[0];
    uint slot = (uint)IniParams.Load(int2(0, 0)).x;
    uint i = thread_id.x;
    if (slot >= params.z)
        return;
    if (i == 0)
        Store[slot * params.w] = float4(0, 0, 0, 0);
    if (i < 5)
        Records[slot * 5 + i] = float4(0, 0, 0, 0);
    if (i < params.y)
        Owners[slot * params.y + i] = float4(0, 0, 0, 0);
}
"""
