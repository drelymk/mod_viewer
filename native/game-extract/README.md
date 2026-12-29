# Direct game extraction helper

Mod Viewer owns this small process. It calls CUE4Parse directly, using the exact
parser revision previously exercised through CUE4Parse-MCP 1.2.0:
`cb909733773daea9015a67f6955d6f2ec24d3629`. Replacing the wrapper does not upgrade
the parser. No upstream MCP or hosting code is built, invoked or downloaded.

NTE uses the same protocol with a different launch form:
`--game nte --content <HT/Content> --mappings <file.usmap> --work <dir>`. Its first request is
`{"op":"key","key":"0x…"}` (64 hex digits), which is the only place the AES key is sent; it is never
on the command line. NTE packages appear under the virtual `Client/Content/` namespace, and
texture exports read the `base` tier.

Unreal `previewMesh` takes a virtual package path, optional materials and the profile's
`limits` object (vertices, indices, uv_values and buffer_mib). It selects one top-level skeletal
mesh and writes one private `preview.bin` before returning the version 1 JSON descriptor.
The client consumes the buffer before another command. All spans are consecutive and
little-endian, with counts from the descriptor. Each vertex has position, unit normal and
first UV (eight floats), followed after all vertices by extra UV channels (two floats per
vertex), uint32 indices, section pairs (first index and count), bones (int32 parent and
ten floats for translation, quaternion and scale), influences (uint16 skeleton index,
uint32 vertex and float weight) and morphs (six delta floats and uint32 vertex per row).
The descriptor supplies bone and morph names. Section material and skeleton references
are still resolved through package property metadata. Explicit mesh exports keep UEFormat.

For NTE only, JSON export tolerates a sub-object the pinned parser cannot read (notify objects with
instanced-struct arrays): it is written as a row with `"Unreadable": true` and no properties, so one
unsupported notify no longer fails the whole montage. The package's own asset must still read.

For the supported UE5.4 and NTE cooked material layouts, JSON rows with inline shader
resources expose `CompiledTextureParameters`, one list of global 2D texture names per
shader map. An empty outer list means the local permutation could not be decoded.
An instance with no local permutation omits the field. The helper reads at most 16 MiB
within the material export, 16 maps and 512 texture records per map. It uses the frozen
image name patches and resource offsets without exporting shader code or loading libraries.

After mounting, every IoStore package id is pointed at the copy a path lookup returns (the archive
read last). The parser indexes ids in mount order, so an import (a clip's Skeleton) could otherwise
load a base-archive copy that a live patch replaced, and the clip would be decoded on the old bones.

The private protocol supports package search (`SkeletalMesh`,
`AnimSequence`, `AnimMontage`, whose property JSON export feeds authored sequences, and `AnimBlueprintGeneratedClass` for NTE physics layers), child folders, a package's name table (NTE character Blueprints whose class
defaults the parser cannot read still name their weapon class there), property JSON, highest-detail UEFormat skeletal
meshes with morph targets and ActorX animations. For prop textures it also writes one
Texture2D's stored top mip as raw bytes with its size, pixel format and sRGB flag. Textures are
read from a quality-tier folder (`HD` or `UHD` beside `Paks`), mounted lazily as a
separate provider so it never changes package resolution for the main archives; a
missing top level is never replaced by a smaller one. Mesh exports disable materials
and textures; property exports retain decoded animation curves. One provider remains mounted until the extraction job finishes; closing
or cancelling the job terminates the process before staging cleanup. Responses
are atomic files in private staging, with bounded JSON requests and responses.
The Python client checks the private work directory before each command, during
the existing 50 ms response polling loop and on completion. Any file over 160 MiB
or combined native output over 4 GiB terminates the helper through the existing
error path before staging cleanup. These are monitored budgets, not filesystem
quotas: a write can overshoot between checks. The helper's response-size limit
and Python's per-format read limits remain separate checks.
Only staged descendants can receive exports. Public AES data is bundled as
`keys.json` beside the helper and verified by the existing runtime manifest.

Build from the repository root:

```text
python tools/build_game_extract.py --verify-format
```

Build prerequisites are .NET SDK 10.0.100 or a compatible newer stable SDK,
CMake 3.16+ and a Windows x64 C++
compiler (MSVC or MinGW). The parser already requires .NET 10; the helper bundles
the same 10.0.13 runtime used by the previous extractor. End users need no SDK.
`src/build.py` builds and includes the helper automatically. Generated files live
under the ignored assets and quality-report directories.

Both helper builds check the SDK selected by their `global.json` before
restoring packages. They use `dotnet` on PATH or an explicit `--dotnet` executable.
The main application build checks both helpers before installing dependencies or
downloading assets and forwards its `--dotnet` option to them. A missing SDK prints
a prerequisite warning with the required version and installation guidance, then
stops without a traceback. The SDK policy prefers the declared baseline and allows
newer stable SDKs when needed, including newer major releases. A runtime-only installation is insufficient. No local
cache directory is assumed, and this check does not install or download an SDK.

Parser, ACL, RTM, public WuWa AES keys and decoder archives have fixed revisions and SHA-256 checksums
in the build tool. The native library contains only the required ACL decoder;
Oodle and zlib use pinned upstream decoder binaries. NuGet restores use committed
lock files in `locks/`, including transitive content hashes. To intentionally
change dependencies, review the pins, run the build tool with `--update-locks`,
and verify geometry, skeletons and animation samples before accepting the change.
Never select a floating/latest parser or trim its reflection-based serializers.
No network access is needed for extraction. A game update may require a new
viewer build with updated keys or parser support; no runtime key fallback exists.

The unchanged conversion library carries ImageSharp 3.1.12 and its upstream
license and [vulnerability advisories](https://www.nuget.org/packages/SixLabors.ImageSharp/3.1.12).
At the pinned parser revision, ImageSharp operations belong to landscape
heightmap conversion (`LandscapeMeshDto` and `LandscapeMeshExporter`), which
the helper never instantiates. Mesh export explicitly uses `SkinnedAssetExporter`
(or `StaticMeshExporter` for a static mesh) and UEFormat; `MeshExporter.EnqueueMaterials` returns immediately when
`ExportMaterials` is false. Animation export uses ActorX. Search, property
JSON and the raw texture read deserialize packages without invoking image decoding,
encoding or processing.
The affected TIFF, ICC and histogram operations are therefore unreachable through
these extraction operations. Retain the locked dependency and visible restore
warnings; reassess this conclusion before enabling landscape or image exports.
Package metadata and license texts are shipped in `licenses/`.

The portable app packs both helpers into `assets/extractors.zip`, storing identical
runtime files once and excluding debug symbols. It verifies and unpacks only the
requested helper into a private temporary directory on explicit extraction. The
existing runtime manifest checks still run before execution. This keeps the app
self-contained and offline while avoiding two copies of the same .NET payload.
Source publish folders and dependency versions remain unchanged.
