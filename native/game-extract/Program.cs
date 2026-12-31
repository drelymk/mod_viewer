using CUE4Parse;
using CUE4Parse.UE4.Assets.Exports.Animation.ACL;
using CUE4Parse_Conversion.Animations;
using CUE4Parse.Compression;
using CUE4Parse.Encryption.Aes;
using CUE4Parse.FileProvider;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.UE4.Assets;
using CUE4Parse.UE4.Assets.Exports.Animation;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Objects.Core.Misc;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.UE4.Versions;
using CUE4Parse.Utils;
using CUE4Parse_Conversion;
using CUE4Parse_Conversion.Dto;
using CUE4Parse_Conversion.Writers;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse_Conversion.Options;
using CUE4Parse_Conversion.Exporters;
using CUE4Parse.UE4.Assets.Exports.Engine;
using CUE4Parse.UE4.IO;
using CUE4Parse.UE4.IO.Objects;
using CUE4Parse.UE4.Readers;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Diagnostics.CodeAnalysis;

namespace ModViewer.GameExtract;

internal static class Program
{
    // No general CLI, hosting framework or MCP surface: one private extraction job.
    public static async Task<int> Main(string[] args)
    {
        UMaterialInterface.ReadTextureUniforms = TextureUniforms.Read;
        if (args is ["--self-test"])
        {
            Contract.Verify();
            _ = GameSession.LoadKeys();
            if (!CUE4ParseNatives.IsFeatureAvailable("ACL\0"u8)) throw new InvalidOperationException("ACL decoder is missing.");
            Console.WriteLine("Extraction contract checks passed.");
            return 0;
        }
        GameLayout layout;
        string work;
        if (args is ["--paks", var paks, "--work", var wuwaWork]) (layout, work) = (GameLayout.WuWa(paks), wuwaWork);
        else if (args is ["--game", "nte", "--content", var content, "--mappings", var mappings, "--work", var nteWork])
            (layout, work) = (GameLayout.Nte(content, mappings), nteWork);
        else if (args is ["--game", "archive", "--root", var archiveRoot, "--work", var archiveWork])
            (layout, work) = (GameLayout.Archive(archiveRoot), archiveWork);
        else return 2;
        work = Path.GetFullPath(work);
        Globals.FatalObjectSerializationErrors = true;
        // Upstream diagnostics can contain private game information. Never publish them.
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        using var session = new GameSession(layout, work);
        string? line;
        while ((line = await Console.In.ReadLineAsync()) is not null)
        {
            if (line.Length > 256 * 1024) return 2;
            var request = JObject.Parse(line);
            var id = (int?)request["id"] ?? 0;
            if (id < 1) return 2;
            object response;
            try { response = await session.Execute(request); }
            catch { response = new { error = "Game extraction failed." }; }
            var target = Path.Combine(work, $"command-{id}.json");
            await File.WriteAllTextAsync(target + ".tmp", JsonConvert.SerializeObject(response));
            File.Move(target + ".tmp", target);
        }
        return 0;
    }
}

// One supported game installation. WuWa bundles its public keys; NTE receives its user-supplied main
// key in the first protocol request (never on the command line) and needs a mappings file for its
// unversioned packages. An archive game (a game profile's ``unreal_archive``) receives its whole layout
// in a ``layout`` request, then its key. Every game's packages are exposed under the same virtual
// Client/Content/ namespace.
internal sealed record GameLayout(string Game, string Root, string? Mappings, EGame Version, string RealPrefix,
    string[]? Folders = null, bool Recursive = false, bool Configured = true, bool ReadContainerSoftReferences = true,
    string[]? ArchiveSubset = null, bool TraceArchives = false)
{
    public static GameLayout WuWa(string paks) => new("wuwa", paks, null, EGame.GAME_WutheringWaves, Contract.VirtualPrefix);
    public static GameLayout Nte(string content, string mappings) =>
        new("nte", content, mappings, EGame.GAME_NevernessToEverness, "HT/Content/");
    public static GameLayout Archive(string root) => new("archive", root, null, EGame.GAME_UE4_LATEST, "", Configured: false);
    public bool UserKey => Game is "nte" or "archive";

    public string Virtual(string path) =>
        path.StartsWith(RealPrefix, StringComparison.OrdinalIgnoreCase) ? Contract.VirtualPrefix + path[RealPrefix.Length..] : path;

    public string Real(string path) =>
        path.StartsWith(Contract.VirtualPrefix, StringComparison.OrdinalIgnoreCase) ? RealPrefix + path[Contract.VirtualPrefix.Length..] : path;
}

internal sealed class GameSession(GameLayout layout, string work) : IDisposable
{
    private List<KeyValuePair<FGuid, FAesKey>>? userKeys;
    private DefaultFileProvider? provider;
    private readonly Dictionary<string, DefaultFileProvider> tiers = new(StringComparer.Ordinal);
    private string[] packages = [];
    // Package mods: unencrypted containers mounted above every game archive (view-only).
    private const long TopReadOrder = 1_000_000;
    private string[] overlay = [];
    private string[] resolvedPackages = [];
    private readonly List<IoStoreReader> overlays = [];
    private readonly Dictionary<string, string[]> types = new(StringComparer.OrdinalIgnoreCase);

    internal static List<KeyValuePair<FGuid, FAesKey>> LoadKeys()
    {
        using var keyReader = File.OpenText(Path.Combine(AppContext.BaseDirectory, "keys.json"));
        var text = new char[1024 * 1024 + 1];
        var length = keyReader.ReadBlock(text);
        if (length == text.Length) throw new InvalidDataException();
        var keys = JObject.Parse(new string(text, 0, length));
        var main = new FAesKey((string?)keys["mainKey"] ?? throw new InvalidDataException());
        var keyPairs = new List<KeyValuePair<FGuid, FAesKey>> { new(default, main) };
        foreach (var key in keys["dynamicKeys"] ?? new JArray())
            keyPairs.Add(new(new FGuid((string?)key["guid"] ?? ""), new FAesKey((string?)key["key"] ?? "")));
        return keyPairs;
    }

    private async Task Mount(bool headersOnly = false)
    {
        if (provider is not null) return;
        if (!layout.Configured) throw new InvalidDataException();
        // Explicit existing paths prevent the upstream helpers' download fallback.
        foreach (var name in new[] { "oodle-data-shared.dll", "zlib-ng2.dll", "CUE4Parse-Natives.dll" })
            if (!File.Exists(Path.Combine(AppContext.BaseDirectory, name))) throw new FileNotFoundException();
        await OodleHelper.InitializeAsync(Path.Combine(AppContext.BaseDirectory, "oodle-data-shared.dll"));
        await ZlibHelper.InitializeAsync(Path.Combine(AppContext.BaseDirectory, "zlib-ng2.dll"));
        var mounted = await Open(layout, layout.Root, userKeys);
        try { MountOverlay(mounted); }
        catch { mounted.Dispose(); throw; }
        if (headersOnly) { provider = mounted; return; }
        if (layout.RealPrefix.Length == 0)
        {
            var roots = mounted.Files.Values.Where(file => file.IsUePackage)
                .Select(file => file.PathWithoutExtension.Split('/'))
                .Where(parts => parts.Length >= 3 && parts[1].Equals("Content", StringComparison.OrdinalIgnoreCase)
                    && !parts[0].Equals("Engine", StringComparison.OrdinalIgnoreCase))
                .Select(parts => parts[0] + "/Content/").Distinct(StringComparer.OrdinalIgnoreCase).Take(2).ToArray();
            // FixPath caches the project name during mount. Keep exported /Game paths in that namespace.
            if (roots.Length == 0 && resolvedPackages.Length > 0)
                roots = [Contract.Segment(mounted.ProjectName) + "/Content/"];
            if (roots.Length != 1) { mounted.Dispose(); throw new InvalidDataException(); }
            layout = layout with { RealPrefix = roots[0] };
        }
        if (resolvedPackages.Length > 0)
        {
            try { Relabel(mounted); }
            catch { mounted.Dispose(); throw; }
        }
        packages = mounted.Files.Values.Where(file => file.IsUePackage)
            .Select(file => file.PathWithoutExtension).Where(path => path.StartsWith(layout.RealPrefix, StringComparison.OrdinalIgnoreCase))
            .Select(layout.Virtual).Distinct(StringComparer.OrdinalIgnoreCase).Order(StringComparer.OrdinalIgnoreCase).ToArray();
        // Containers a wrong user key cannot decrypt are skipped silently; an empty game is an error.
        if (layout.UserKey && packages.Length == 0)
        {
            mounted.Dispose();
            throw new InvalidDataException();
        }
        provider = mounted;
    }

    private static async Task<DefaultFileProvider> Open(GameLayout layout, string directory,
        List<KeyValuePair<FGuid, FAesKey>>? userKeys)
    {
        var standalone = layout.Folders is null && layout.ArchiveSubset is not null;
        List<KeyValuePair<FGuid, FAesKey>> keyPairs = standalone ? [] : layout.UserKey ? userKeys ?? throw new InvalidDataException() : LoadKeys();
        var main = keyPairs.FirstOrDefault().Value;
        // NTE: base archives sit directly in Paks (subfolders there hold user mods, never mounted) and
        // live patches in PatchPaks beside it. An archive game names its folders below the game root;
        // the first must exist, the others are optional (downloaded content may be absent).
        if (layout.Folders is { Length: > 0 } folders && !Directory.Exists(Contract.Folder(directory, folders[0])))
            throw new DirectoryNotFoundException();
        var mounted = standalone
            ? new ArchiveProvider(new DirectoryInfo(directory), [], SearchOption.TopDirectoryOnly,
                new VersionContainer(layout.Version, optionOverrides: new Dictionary<string, bool>
                {
                    ["IoStore.ReadContainerSoftReferences"] = layout.ReadContainerSoftReferences
                }), layout.ArchiveSubset, false)
            : layout.Folders is { Length: > 0 } archiveFolders
            ? new ArchiveProvider(new DirectoryInfo(Contract.Folder(directory, archiveFolders[0])),
                archiveFolders.Skip(1).Select(folder => new DirectoryInfo(Contract.Folder(directory, folder))).Where(folder => folder.Exists).ToArray(),
                layout.Recursive ? SearchOption.AllDirectories : SearchOption.TopDirectoryOnly,
                new VersionContainer(layout.Version, optionOverrides: new Dictionary<string, bool>
                {
                    ["IoStore.ReadContainerSoftReferences"] = layout.ReadContainerSoftReferences
                }), layout.ArchiveSubset, layout.TraceArchives)
            : layout.UserKey
            ? new DefaultFileProvider(new DirectoryInfo(Path.Combine(directory, "Paks")),
                [new DirectoryInfo(Path.Combine(directory, "PatchPaks"))], SearchOption.TopDirectoryOnly,
                new VersionContainer(layout.Version), StringComparer.OrdinalIgnoreCase)
            : new DefaultFileProvider(directory, SearchOption.AllDirectories,
                new VersionContainer(layout.Version), StringComparer.OrdinalIgnoreCase);
        try
        {
            if (layout.Mappings is not null)
                mounted.MappingsContainer = new CUE4Parse.MappingsProvider.Usmap.FileUsmapTypeMappingsProvider(layout.Mappings);
            if (standalone) ((ArchiveProvider)mounted).UseEngineScripts();
            mounted.Initialize();
            await mounted.SubmitKeysAsync(keyPairs);
            await mounted.MountAsync();
            foreach (var reader in mounted.MountedVfs.Concat(mounted.UnloadedVfs))
                if (reader.AesKey is null) reader.AesKey = main;
            if (mounted.UnloadedVfs.Count > 0) await mounted.MountAsync();
            mounted.PostMount();
            mounted.LoadVirtualPaths();
            PreferPatchedPackages(mounted);
            return mounted;
        }
        catch { mounted.Dispose(); throw; }
    }

    // Each overlay container is mounted at an explicit read order above every game archive, so its packages win
    // path lookups and imports by id, like a mod the game loads last. Nothing is decrypted or written.
    private void MountOverlay(DefaultFileProvider mounted)
    {
        for (var index = 0; index < overlay.Length; index++)
        {
            var reader = new IoStoreReader(new FileInfo(overlay[index]), EIoStoreTocReadOptions.ReadDirectoryIndex, mounted.Versions);
            overlays.Add(reader);
            if (reader.IsEncrypted || !reader.HasDirectoryIndex) throw new InvalidDataException();
            reader.Mount(StringComparer.OrdinalIgnoreCase);
            mounted.Files.AddFiles(reader.Files, TopReadOrder + index, reader.PackageIdIndex);
        }
        if (overlay.Length > 0) PreferPatchedPackages(mounted);
    }

    private static (IReadOnlyDictionary<string, GameFile>, Dictionary<FPackageId, GameFile>) Relabeled(
        IoStoreReader reader, Dictionary<string, string> stems)
    {
        if (stems.Count == 0) return (reader.Files, reader.PackageIdIndex);
        var chunks = new Dictionary<FIoChunkId, uint>();
        for (var index = 0; index < reader.TocResource.ChunkIds.Length; index++)
            chunks[reader.TocResource.ChunkIds[index]] = (uint)index;
        var files = new Dictionary<string, GameFile>(StringComparer.OrdinalIgnoreCase);
        var relabeled = new Dictionary<GameFile, GameFile>(ReferenceEqualityComparer.Instance);
        foreach (var file in reader.Files.Values)
        {
            var target = file;
            if (file is FIoStoreEntry entry && stems.TryGetValue(file.PathWithoutExtension, out var stem))
            {
                target = new FIoStoreEntry(reader, stem + "." + file.Extension, chunks[entry.ChunkId]);
                relabeled[file] = target;
            }
            if (!files.TryAdd(target.Path, target)) throw new InvalidDataException();
        }
        var byId = reader.PackageIdIndex.ToDictionary(pair => pair.Key, pair => relabeled.GetValueOrDefault(pair.Value, pair.Value));
        return (files, byId);
    }

    // A directory index only labels a package; the game loads it by id. The caller names the packages to serve under
    // another path, and each new label must hash to the package's own id, which proves the mod replaces that package.
    private void Relabel(DefaultFileProvider mounted)
    {
        var targets = resolvedPackages.ToDictionary(
            path => FPackageId.FromName("/Game/" + path[Contract.VirtualPrefix.Length..]).id,
            layout.Real);
        var readers = mounted.MountedVfs.ToArray();
        mounted.Files.Clear();
        var seen = new HashSet<ulong>();
        foreach (var vfs in readers)
        {
            if (vfs is IoStoreReader reader)
            {
                // Labels are local to a container. Different containers may use the same placeholder.
                var stems = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                foreach (var file in reader.Files.Values)
                {
                    if (file is not FIoStoreEntry { IsPackageData: true, IsOptionalPackage: false } entry) continue;
                    var id = entry.ChunkId.AsPackageId().id;
                    if (!targets.TryGetValue(id, out var target)) continue;
                    if (!seen.Add(id)) throw new InvalidDataException();
                    stems.Add(entry.PathWithoutExtension, target);
                }
                var (files, ids) = Relabeled(reader, stems);
                mounted.Files.AddFiles(files, reader.ReadOrder, ids);
            }
            else mounted.Files.AddFiles(vfs.Files, vfs.ReadOrder);
        }
        if (seen.Count != targets.Count) throw new InvalidDataException();
    }

    internal static Dictionary<string, GameFile> PathWinners(DefaultFileProvider mounted)
    {
        // The pinned provider enumerates in the same descending read order as TryGetValue.
        // Keep the first entry for each path so we sort the containers only once per mount.
        var winners = new Dictionary<string, GameFile>(mounted.Files.Count, mounted.PathComparer);
        foreach (var (path, file) in mounted.Files) winners.TryAdd(path, file);
        return winners;
    }

    // A package imported by another (a clip's Skeleton) is found by its id, which the parser indexes in mount
    // order, while a path lookup takes the archive read last. When a live patch replaces a package (NTE's
    // PatchPaks), both must be the patched copy: a clip decoded against the base copy of a since-extended
    // Skeleton puts its tracks on the wrong bones. Point every id at the copy its path resolves to.
    private static void PreferPatchedPackages(DefaultFileProvider mounted)
    {
        if (mounted.FilesById.Count == 0) return;
        var winners = PathWinners(mounted);
        var corrections = new Dictionary<FPackageId, GameFile>();
        foreach (var (id, file) in mounted.FilesById)
            if (winners.TryGetValue(file.Path, out var winner) && !ReferenceEquals(winner, file)
                && winner is FIoStoreEntry { IsPackageData: true, IsOptionalPackage: false } entry && entry.ChunkId.AsPackageId().Equals(id))
                corrections[id] = winner;
        if (corrections.Count > 0) mounted.Files.AddFiles(new Dictionary<string, GameFile>(), 0, corrections);
    }

    // Character textures ship in separate quality-tier archives beside the main Paks
    // folder. Each tier is its own provider, so it never changes package resolution
    // for meshes, metadata or animations.
    private async Task<DefaultFileProvider> Tier(string? name)
    {
        // Some shared WuWa textures and NTE textures live in the main archives.
        if (name == "base") return provider!;
        if (layout.UserKey) throw new InvalidDataException();
        if (name is not ("HD" or "UHD")) throw new InvalidDataException();
        if (tiers.TryGetValue(name, out var existing)) return existing;
        var parent = Path.GetDirectoryName(Path.GetFullPath(layout.Root).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar))
            ?? throw new DirectoryNotFoundException();
        var directory = Path.Combine(parent, name);
        if (!Directory.Exists(directory)) throw new DirectoryNotFoundException();
        var mounted = await Open(layout, directory, null);
        tiers.Add(name, mounted);
        return mounted;
    }

    // Read only the Zen summary and the selected name. Never deserialize exports during discovery.
    private static string? HeaderName(FIoStoreEntry entry)
    {
        var size = (uint)Math.Min(entry.Size, 1024 * 1024);
        if (size < 64) return null;
        using var ar = entry.CreateReader(new CUE4Parse.UE4.Assets.Objects.FByteBulkDataHeader(0, 0, size, 0, default));
        return ReadZenName(ar, entry.Size);
    }

    internal static string? ReadZenName(FArchive ar, long packageSize)
    {
        if (ar.Game < EGame.GAME_UE5_0 || ar.Length < 64) return null;
        var summary = new FZenPackageSummary(ar);
        if (summary.Name.IsGlobal || summary.HeaderSize > packageSize) return null;
        var end = Math.Min(ar.Length, summary.HeaderSize);
        if (summary.bHasVersioningInfo != 0)
        {
            // Zen version, UE4/UE5 and licensee versions, then optimized custom versions.
            if (ar.Position + 20 > end) return null;
            ar.Position += 16;
            var versions = ar.Read<int>();
            if (versions is < 0 or > 4096) return null;
            ar.Position += 20 * versions;
        }
        if (ar.Ver >= EUnrealEngineObjectUE5Version.VERSE_CELLS) ar.Position += 8;
        if (ar.Position + 16 > end) return null;
        var count = ar.Read<int>();
        if (count is < 1 or > 100000 || summary.Name.NameIndex >= count) return null;
        ar.Position += 12 + 8 * count;
        var offset = ar.Position + 2 * count;
        if (offset > end) return null;
        for (var i = 0; i <= summary.Name.NameIndex; i++)
        {
            var header = ar.Read<FSerializedNameHeader>();
            var length = (int)header.Length * (header.IsUtf16 ? 2 : 1);
            if (offset + length > end) return null;
            if (i == summary.Name.NameIndex)
            {
                if (length > 4096) return null;
                ar.Position = offset;
                var encoding = header.IsUtf16 ? System.Text.Encoding.Unicode : System.Text.Encoding.UTF8;
                var text = encoding.GetString(ar.ReadBytes(length));
                return summary.Name.ExtraIndex == 0 ? text : text + "_" + (summary.Name.ExtraIndex - 1);
            }
            offset += length;
        }
        return null;
    }

    // Virtual names only. Native file destinations still require Contract.Segment.
    private static string VirtualIdentity(string path)
    {
        if (path.Length > 1024 || !path.StartsWith(Contract.VirtualPrefix, StringComparison.Ordinal))
            throw new InvalidDataException();
        foreach (var segment in path.Split('/'))
            if (segment.Length is < 1 or > 256 || segment.Any(c => !char.IsLetterOrDigit(c) && c is not ('_' or '-')))
                throw new InvalidDataException();
        return path;
    }

    private object PackageHeaders(ulong[] ids)
    {
        if (ids.Length > 4096) throw new InvalidDataException();
        var requested = ids.ToHashSet();
        var names = new Dictionary<ulong, string>();
        foreach (var reader in provider!.MountedVfs.OfType<IoStoreReader>())
            foreach (var file in reader.Files.Values)
            {
                if (file is not FIoStoreEntry { IsPackageData: true, IsOptionalPackage: false } entry) continue;
                var id = entry.ChunkId.AsPackageId().id;
                if (!requested.Remove(id)) continue;
                try
                {
                    var name = HeaderName(entry);
                    if (name is not null && name.StartsWith("/Game/", StringComparison.OrdinalIgnoreCase)
                        && FPackageId.FromName(name).id == id)
                        names[id] = VirtualIdentity(Contract.VirtualPrefix + name[6..]);
                }
                catch (Exception error) when (error is not OutOfMemoryException) { /* Ignore unreadable optional headers. */ }
            }
        return new { names };
    }

    public async Task<object> Execute(JObject request)
    {
        var operation = (string?)request["op"];
        if (operation == "layout")
        {
            // An archive game's layout: accepted once, before its key and before mounting.
            if (layout.Configured || userKeys is not null || provider is not null) throw new InvalidDataException();
            layout = Contract.ArchiveLayout(layout.Root, request);
            return new { ok = true };
        }
        if (operation == "key")
        {
            // Accepted once, after the layout and before mounting, and only for games whose key the user supplies.
            if (!layout.UserKey || !layout.Configured || userKeys is not null || provider is not null) throw new InvalidDataException();
            userKeys = Contract.UserKeys(request, layout.Game == "archive");
            return new { ok = true };
        }
        if (operation is "standalone" or "packageHeaders")
        {
            if (layout.Configured || provider is not null) throw new InvalidDataException();
            var files = request["files"]?.ToObject<string[]>();
            if (files is null || files.Length is < 1 or > 64) throw new InvalidDataException();
            foreach (var file in files)
            {
                if (!Path.IsPathFullyQualified(file) || !Path.GetFullPath(file).StartsWith(
                    Path.TrimEndingDirectorySeparator(Path.GetFullPath(layout.Root)) + Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
                if (file.EndsWith(".utoc", StringComparison.OrdinalIgnoreCase)) Contract.Container(file);
                else if (!file.EndsWith(".pak", StringComparison.OrdinalIgnoreCase) || !File.Exists(file)
                    || File.GetAttributes(file).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
            }
            var version = (string?)request["engine"] switch
            {
                "ue4" => EGame.GAME_UE4_LATEST,
                "ue5" => EGame.GAME_UE5_LATEST,
                "ue54" => EGame.GAME_UE5_4,
                string engine when engine.StartsWith("GAME_", StringComparison.Ordinal) &&
                    Enum.TryParse<EGame>(engine, out var game) && Enum.IsDefined(game) => game,
                _ => throw new InvalidDataException()
            };
            layout = layout with
            {
                Configured = true,
                Version = version,
                ArchiveSubset = files,
                Mappings = Contract.Mappings(request),
                ReadContainerSoftReferences = (bool?)request["readContainerSoftReferences"] ?? true
            };
            resolvedPackages = request["resolvedPackages"]?.ToObject<string[]>() ?? [];
            if (resolvedPackages.Length > 65536) throw new InvalidDataException();
            foreach (var package in resolvedPackages) VirtualIdentity(package);
            if (operation == "packageHeaders")
            {
                if (files.Length != 1 || !files[0].EndsWith(".utoc", StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException();
                await Mount(headersOnly: true);
                return PackageHeaders(request["ids"]?.ToObject<ulong[]>() ?? []);
            }
            await Mount();
            return new { count = packages.Length };
        }
        if (operation == "overlay")
        {
            // Accepted once, after the key and before mounting, and only for the user-keyed game.
            if (!layout.UserKey || userKeys is null || overlay.Length > 0 || provider is not null) throw new InvalidDataException();
            var containers = request["containers"]?.ToObject<string[]>();
            if (containers is null || containers.Length is < 1 or > 32) throw new InvalidDataException();
            overlay = containers.Select(Contract.Container).ToArray();
            return new { ok = true };
        }
        if (operation == "previewMesh" && layout.UserKey)
        {
            await Mount();
            return PreviewMesh(Contract.Package((string?)request["path"]),
                request["materials"]?.ToObject<string[]>() ?? [],
                request["limits"] as JObject ?? throw new InvalidDataException());
        }
        if (operation == "archiveUsage" && layout.TraceArchives && provider is ArchiveProvider traced)
            return new { archives = traced.UsedArchives(layout.Root, (bool?)request["reset"] ?? false), mounted = traced.MountedVfs.Count };
        if (operation is not ("search" or "folders" or "names" or "export" or "batch")) throw new InvalidDataException();
        await Mount();
        if (operation == "names")
        {
            // A package's name table: the only readable trace of soft references held by exports the parser cannot read.
            var names = Load(Contract.Package((string?)request["path"])).NameMap.Select(entry => entry.Name ?? "").ToArray();
            if (names.Length > 65536) throw new InvalidDataException();
            return new { names };
        }
        if (operation == "folders")
        {
            var prefix = Contract.Package((string?)request["folder"]) + "/";
            return new
            {
                folders = Under(prefix).Select(path => (path, end: path.IndexOf('/', prefix.Length)))
                    .Where(item => item.end >= 0).Select(item => item.path[prefix.Length..item.end])
                    .Distinct(StringComparer.OrdinalIgnoreCase).Order(StringComparer.OrdinalIgnoreCase).ToArray()
            };
        }
        if (operation == "search") return Search(request);
        var kind = (string?)request["kind"];
        if (kind is not ("json" or "mesh" or "anim" or "additive" or "texture")) throw new InvalidDataException();
        var destination = Contract.Destination(work, (string?)request["outDir"]);
        if (kind == "texture")
        {
            if (operation != "export") throw new InvalidDataException();
            return await ExportTexture(await Tier((string?)request["tier"]), Contract.Package((string?)request["path"]), destination,
                (int?)request["exportIndex"], (string?)request["exportName"]);
        }
        var paths = operation == "batch" ? request["paths"]?.ToObject<string[]>() : [(string?)request["path"] ?? ""];
        if (paths is null || paths.Length is < 1 or > 500) throw new InvalidDataException();
        foreach (var path in paths) Contract.Package(path);
        if (operation == "export") return new { rootFiles = await Export(kind, paths[0], destination) };
        var items = new List<object>();
        foreach (var path in paths)
        {
            try { items.Add(new { path, state = "completed", rootFiles = await Export(kind, path, destination), failures = Array.Empty<string>() }); }
            catch { items.Add(new { path, state = "failed", rootFiles = Array.Empty<string>(), failures = new[] { "Export failed." } }); }
        }
        return new { items };
    }

    private IEnumerable<string> Under(string prefix)
    {
        int lo = 0, hi = packages.Length;
        while (lo < hi)
        {
            int mid = lo + (hi - lo) / 2;
            if (StringComparer.OrdinalIgnoreCase.Compare(packages[mid], prefix) < 0) lo = mid + 1;
            else hi = mid;
        }
        for (; lo < packages.Length && packages[lo].StartsWith(prefix, StringComparison.OrdinalIgnoreCase); lo++)
            yield return packages[lo];
    }

    private object Search(JObject request)
    {
        var kind = (string?)request["type"];
        if (kind is not ("Texture2D" or "StaticMesh" or "SkeletalMesh" or "AnimSequence" or "AnimMontage" or "AnimBlueprintGeneratedClass")) throw new InvalidDataException();
        var prefix = (string?)request["under"] == "Client/Content" && layout.ArchiveSubset is not null
            ? Contract.VirtualPrefix : Contract.Package((string?)request["under"]) + "/";
        var recursive = (bool?)request["recursive"] ?? true;
        var terms = ((string?)request["query"] ?? "").Split(' ', StringSplitOptions.RemoveEmptyEntries);
        var candidates = Under(prefix).Where(path => (recursive || path.IndexOf('/', prefix.Length) < 0)
            && terms.All(term => path.Contains(term, StringComparison.OrdinalIgnoreCase)));
        var hits = new List<object>();
        var scanned = 0;
        foreach (var path in candidates)
        {
            if (++scanned > 20000 || hits.Count == 501) return new { truncated = true, results = hits.Take(500) };
            if (!types.TryGetValue(path, out var exports))
            {
                try
                {
                    var package = Load(path);
                    exports = Enumerable.Range(1, package.ExportMapLength)
                        .Select(index => package.ResolvePackageIndex(new FPackageIndex(package, index))?.Class?.Name.Text ?? "").ToArray();
                    // Type lookup alone never follows a sequence's Skeleton. Trace the same package
                    // imports as metadata export without decoding tracks or staging every clip.
                    if (layout.TraceArchives && package is IoPackage io &&
                        (exports.Contains("AnimSequence") || exports.Contains("AnimMontage")))
                        _ = io.ImportedPackages.Value;
                }
                catch { exports = []; }
                types.Add(path, exports);
            }
            if (exports.Contains(kind)) hits.Add(new { path });
        }
        return new { truncated = hits.Count > 500, results = hits.Take(500) };
    }

    private IPackage Load(string path) => Load(provider!, path);

    private IPackage Load(DefaultFileProvider source, string path)
    {
        path = layout.Real(Contract.Package(path));
        foreach (var extension in new[] { ".uasset", ".umap" })
            if (source.TryGetGameFile(path + extension, out var file)) return source.LoadPackage(file);
        throw new FileNotFoundException();
    }

    // The stored top mip of one Texture2D, unchanged: no image decoding or conversion.
    private async Task<object> ExportTexture(DefaultFileProvider source, string path, string destination, int? exportIndex, string? exportName)
    {
        var exports = Load(source, path).ExportsLazy;
        // ObjectPath indexes the entire export table, including non-texture exports.
        var candidates = exportIndex is int index
            ? exports.Where((_, i) => i == index)
            : exports.AsEnumerable();
        var textures = candidates.Select(export => export.Value).OfType<UTexture2D>()
            .Where(item => exportName is null || item.Name == exportName).Take(2).ToArray();
        if (textures.Length != 1) return new { textureError = textures.Length == 0 ? "missing" : "ambiguous" };
        var texture = textures[0];
        if (texture.PlatformData?.Mips is not { Length: > 0 } mips) throw new InvalidDataException();
        Contract.Segment(texture.Name);
        var mip = texture.GetFirstMip();
        // A missing top level (streamed elsewhere) is never replaced by a smaller one.
        if (mip is null || mip.SizeX != mips[0].SizeX || mip.SizeY != mips[0].SizeY || mip.BulkData?.Data is not { Length: > 0 } data)
            throw new InvalidDataException();
        var target = Contract.Destination(destination, Path.Combine(destination, path + ".mip"));
        Directory.CreateDirectory(Path.GetDirectoryName(target)!);
        await File.WriteAllBytesAsync(target, data);
        return new
        {
            rootFiles = new[] { target },
            texture = new
            {
                width = mip.SizeX,
                height = mip.SizeY,
                format = texture.Format.ToString(),
                srgb = texture.SRGB,
                compression = texture.CompressionSettings.ToString(),
                group = texture.LODGroup.ToString()
            }
        };
    }

    private static ResolvedObject? Resolve(IPackage package, int index) =>
        package.ResolvePackageIndex(new FPackageIndex(package, index + 1));

    // Whether an export is a package's own asset rather than a sub-object (a notify, a morph target);
    // an export that does not resolve counts as top-level so its failure still surfaces.
    private static bool TopLevel([NotNullWhen(false)] ResolvedObject? resolved) => resolved?.Outer is null or ResolvedPackageObject;

    // Every export as JSON. With ``tolerant`` (NTE), a sub-object whose properties the parser cannot read
    // (a notify with an instanced-struct array) becomes an explicit unreadable row instead of failing the
    // whole package; the package's own asset must always read.
    private static void WriteExports(IPackage package, JsonWriter writer, bool tolerant)
    {
        var serializer = JsonSerializer.CreateDefault();
        writer.WriteStartArray();
        for (var index = 0; index < package.ExportsLazy.Length; index++)
        {
            if (!tolerant)
            {
                serializer.Serialize(writer, package.ExportsLazy[index].Value);
                continue;
            }
            JToken token;
            try
            {
                var export = package.ExportsLazy[index].Value;
                token = JToken.FromObject(export, serializer);
                if (export is UMaterialInterface { TextureUniforms: { } maps })
                    token["CompiledTextureParameters"] = JArray.FromObject(maps);
            }
            catch
            {
                var resolved = Resolve(package, index);
                if (TopLevel(resolved)) throw;
                token = new JObject { ["Type"] = resolved.Class?.Name.Text, ["Name"] = resolved.Name.Text, ["Properties"] = null, ["Unreadable"] = true };
            }
            token.WriteTo(writer);
        }
        writer.WriteEndArray();
    }

    // Single-owner session. The client consumes this buffer before issuing another request.
    private object PreviewMesh(string path, string[] materials, JObject limits)
    {
        int Limit(string key, int ceiling)
        {
            if (limits[key] is not { Type: JTokenType.Integer } token ||
                (long)token < 1 || (long)token > ceiling) throw new InvalidDataException();
            return (int)token;
        }
        var maxVertices = Limit("vertices", 2000000);
        var maxIndices = Limit("indices", 12000000);
        var maxUvs = Limit("uv_values", 8000000);
        var maxBytes = Limit("buffer_mib", 256) * 1024 * 1024;
        var package = Load(path);
        var mesh = Enumerable.Range(0, package.ExportsLazy.Length).Where(i => TopLevel(Resolve(package, i)))
            .Select(i => package.ExportsLazy[i].Value).OfType<USkeletalMesh>().Single();
        Contract.Segment(mesh.Name);
        var resolved = Contract.Package(layout.Virtual(new SkinnedAssetExporter(mesh).PackagePath));
        if (!resolved.Equals(path, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        if (materials.Length > 4096 || materials.Any(name => name.Length > 1024) || mesh.Materials.Length > 4096)
            throw new InvalidDataException();
        var candidates = materials.Distinct().ToLookup(name => FPackageId.FromName(name.Split('/')[^1]).id);
        var paths = materials.Distinct().Where(name => name.StartsWith(Contract.VirtualPrefix, StringComparison.Ordinal))
            .ToDictionary(name => name, name => FPackageId.FromName("/Game/" + name[Contract.VirtualPrefix.Length..]));
        string? OriginalMaterial(FPackageIndex? slot)
        {
            if (slot is not { IsImport: true } || package is not IoPackage io ||
                io.ImportedPublicExportHashes is not { } hashes) return null;
            var number = -(long)slot.Index - 1;
            if (number >= io.ImportMap.Length) return null;
            var import = io.ImportMap[number];
            if (!import.IsPackageImport) return null;
            var index = import.AsPackageImportRef.ImportedPublicExportHashIndex;
            if (index >= hashes.Length) return null;
            var packageIndex = import.AsPackageImportRef.ImportedPackageIndex;
            var matches = candidates[hashes[index]].Where(name =>
                !paths.TryGetValue(name, out var id) ||
                (packageIndex < io.ImportedPackageIds.Length && id.Equals(io.ImportedPackageIds[packageIndex])))
                .Take(2).ToArray();
            return matches.Length == 1 ? matches[0] : null;
        }
        mesh.PopulateMorphTargetVerticesData();
        var options = new ExportOptions(exportMaterials: false, exportMorphTargets: true);
        using var dto = new SkeletalMeshDto(mesh, options.MeshQuality, options.NaniteMeshFormat, true);
        var level = dto.LODs.First();
        if (level.Vertices.Length < 1 || level.Vertices.Length > maxVertices ||
            level.Indices.Length < 3 || level.Indices.Length > maxIndices ||
            dto.Bones.Length is < 1 or > 4096 || level.Sections.Length is < 1 or > 4096 ||
            level.ExtraUvs.Length > 15 || level.Vertices.Length * (level.ExtraUvs.Length + 1) > maxUvs)
            throw new InvalidDataException();
        long size = level.Vertices.Length * (32L + 8L * level.ExtraUvs.Length) +
            4L * level.Indices.Length + 8L * level.Sections.Length + 44L * dto.Bones.Length;
        if (size > maxBytes) throw new InvalidDataException();
        using var writer = new BinaryWriter(File.Create(Path.Combine(work, "preview.bin")));
        void Vector(FVector value)
        {
            writer.Write(value.X);
            writer.Write(value.Y);
            writer.Write(value.Z);
        }
        // Each span starts immediately after the previous one. The descriptor fixes counts and strides.
        foreach (var vertex in level.Vertices)
        {
            Vector(vertex.Position);
            var normal = (FVector)vertex.Normal;
            var magnitude = MathF.Sqrt(normal | normal);
            Vector(magnitude == 0 ? normal : normal / magnitude);
            writer.Write(vertex.Uv.U);
            writer.Write(vertex.Uv.V);
        }
        // Direct preview renders UV0. Omit auxiliary channels if they exceed the decoder budget.
        var extraUvs = level.Vertices.Length * (level.ExtraUvs.Length + 1) <= 1000000 ? level.ExtraUvs : [];
        foreach (var channel in extraUvs)
        {
            if (channel.Length != level.Vertices.Length) throw new InvalidDataException();
            foreach (var uv in channel)
            {
                writer.Write(uv.U);
                writer.Write(uv.V);
            }
        }
        foreach (var index in level.Indices) writer.Write(index);
        foreach (var section in level.Sections)
        {
            writer.Write((int)section.FirstIndex);
            writer.Write(checked((int)section.NumFaces * 3));
        }
        for (int i = 0; i < dto.Bones.Length; i++)
            if (dto.Bones[i].ParentIndex < -1 || dto.Bones[i].ParentIndex >= i) throw new InvalidDataException();
        var scales = dto.Bones.GetParentScales();
        for (int i = 0; i < dto.Bones.Length; i++)
        {
            var bone = dto.Bones[i];
            writer.Write(bone.ParentIndex);
            Vector(bone.Transform.Translation * scales[i]);
            var q = bone.Transform.Rotation;
            writer.Write(q.X);
            writer.Write(q.Y);
            writer.Write(q.Z);
            writer.Write(q.W);
            Vector(bone.Transform.Scale3D);
        }
        int influences = 0;
        for (int i = 0; i < level.Vertices.Length; i++)
        {
            var weights = level.Vertices[i].Influences;
            if (weights.Length > 8 || (size += 10L * weights.Length) > maxBytes) throw new InvalidDataException();
            foreach (var weight in weights)
            {
                writer.Write(weight.Bone);
                writer.Write(i);
                writer.Write(weight.Weight);
                influences++;
            }
        }
        if (writer.BaseStream.Position > maxBytes) throw new InvalidDataException();
        var morphs = new List<object>();
        foreach (var reference in dto.MorphTargets ?? [])
        {
            var morph = reference.Load<UMorphTarget>();
            if (morph?.MorphLODModels is null || level.SourceLodIndex >= morph.MorphLODModels.Length) continue;
            var deltas = morph.MorphLODModels[level.SourceLodIndex].Vertices;
            if (deltas.Length == 0) continue;
            if (morphs.Count >= 256 || deltas.Length > level.Vertices.Length ||
                writer.BaseStream.Position + 28L * deltas.Length > maxBytes) throw new InvalidDataException();
            morphs.Add(new { name = morph.Name, count = deltas.Length });
            foreach (var delta in deltas)
            {
                Vector(delta.PositionDelta);
                Vector(delta.TangentZDelta);
                writer.Write(delta.SourceIdx);
            }
        }
        return new
        {
            version = 1,
            name = mesh.Name,
            package = resolved,
            level = level.SourceLodIndex,
            vertices = level.Vertices.Length,
            channels = extraUvs.Length + 1,
            indices = level.Indices.Length,
            sections = level.Sections.Length,
            materialImports = mesh.Materials.Select(OriginalMaterial).ToArray(),
            bones = dto.Bones.Select(b => b.Name).ToArray(),
            influences,
            morphs
        };
    }

    private async Task<string[]> Export(string kind, string path, string destination)
    {
        var package = Load(path);
        if (kind == "json")
        {
            var target = Contract.Destination(destination, Path.Combine(destination, path + ".json"));
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            if (layout.RealPrefix == Contract.VirtualPrefix)
            {
                using var stream = File.CreateText(target);
                using var writer = new JsonTextWriter(stream);
                WriteExports(package, writer, layout.UserKey);
                return [target];
            }
            // Package names inside the export use the game's own mount prefix; report the virtual one.
            var buffer = new StringWriter();
            using (var writer = new JsonTextWriter(buffer)) WriteExports(package, writer, layout.UserKey);
            await File.WriteAllTextAsync(target, buffer.ToString().Replace(layout.RealPrefix, Contract.VirtualPrefix));
            return [target];
        }
        // Only top-level exports can be the asset. Loading every export would also read sub-objects the
        // pinned parser cannot (NTE particle and audio notifies) and fail an otherwise readable clip;
        // the exporter loads what it needs through the asset's own references.
        var roots = Enumerable.Range(0, package.ExportsLazy.Length).Where(index => TopLevel(Resolve(package, index)))
            .Select(index => package.ExportsLazy[index].Value)
            .Where(export => kind == "mesh" ? export is USkeletalMesh or UStaticMesh : export is UAnimSequence).ToArray();
        if (roots.Length != 1) throw new InvalidDataException();
        Contract.Segment(roots[0].Name);
        if (kind == "additive")
        {
            var sequence = (UAnimSequence)roots[0];
            if (!sequence.IsValidAdditive() || sequence.CompressedDataStructure is not FACLCompressedAnimData ||
                sequence.Skeleton?.Load<USkeleton>() is not { } skeleton) throw new InvalidDataException();
            var tracks = sequence.ConvertSequence(skeleton, rawLayer: true).Tracks;
            var target = Contract.Destination(destination, Path.Combine(destination, path + ".layer"));
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            using var output = new BinaryWriter(File.Create(target));
            // Sparse rows in Skeleton order. Unauthored bones have no record.
            output.Write(skeleton.BoneCount);
            for (var i = 0; i < tracks.Count; ++i)
            {
                if (sequence.FindTrackForBoneIndex(i) < 0) continue;
                var track = tracks[i];
                var count = track.KeyPos.Length;
                if (count is < 1 or > 60000 || track.KeyQuat.Length != count || track.KeyScale.Length != count ||
                    output.BaseStream.Position + 8L + count * 40L > 128 * 1024 * 1024) throw new InvalidDataException();
                output.Write(i);
                output.Write(count);
                for (var frame = 0; frame < count; ++frame)
                {
                    var t = track.KeyPos[frame];
                    var q = track.KeyQuat[frame];
                    var s = track.KeyScale[frame];
                    output.Write(t.X); output.Write(t.Y); output.Write(t.Z);
                    output.Write(q.X); output.Write(q.Y); output.Write(q.Z); output.Write(q.W);
                    output.Write(s.X); output.Write(s.Y); output.Write(s.Z);
                }
            }
            return [target];
        }
        ExporterBase exporter = kind == "mesh"
            ? roots[0] is UStaticMesh staticMesh ? new StaticMeshExporter(staticMesh) : new SkinnedAssetExporter((USkinnedAsset)roots[0])
            : new AnimationExporter((UAnimSequence)roots[0]);
        if (!Contract.Package(layout.Virtual(exporter.PackagePath)).Equals(path, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        var session = new ExportSession { MaxDegreeOfParallelism = 1 };
        session.Add(exporter);
        var options = new ExportOptions(meshFormat: kind == "mesh" ? EMeshFormat.UEFormat : EMeshFormat.ActorX,
            exportMaterials: false, exportMorphTargets: true);
        var results = await session.RunAsync(destination, options);
        if (results.Count == 0 || results.Any(result => !result.Success)) throw new InvalidDataException();
        return results.SelectMany(result => result.DiskFilePaths ?? []).Select(file => Contract.Destination(destination, file)).ToArray();
    }

    public void Dispose()
    {
        provider?.Dispose();
        foreach (var reader in overlays) reader.Dispose();
        foreach (var tier in tiers.Values) tier.Dispose();
    }
}

internal static class Contract
{
    public const string VirtualPrefix = "Client/Content/";

    // A 256-bit AES key as 0x followed by 64 hex digits.
    public static string Key(string? value)
    {
        if (value is null || value.Length != 66 || !value.StartsWith("0x", StringComparison.OrdinalIgnoreCase)
            || !value[2..].All(char.IsAsciiHexDigit)) throw new InvalidDataException();
        return value;
    }

    public static List<KeyValuePair<FGuid, FAesKey>> UserKeys(JObject request, bool allowDynamic)
    {
        var keys = new List<KeyValuePair<FGuid, FAesKey>> { new(default, new FAesKey(Key((string?)request["key"]))) };
        if (request["dynamicKeys"] is not { } value) return keys;
        if (!allowDynamic || value is not JArray dynamicKeys || dynamicKeys.Count > 2048) throw new InvalidDataException();
        var identifiers = new HashSet<FGuid> { default };
        foreach (var item in dynamicKeys)
        {
            if (item is not JObject entry || !Guid.TryParseExact((string?)entry["guid"], "N", out var guid))
                throw new InvalidDataException();
            var identifier = new FGuid(guid.ToString("N"));
            if (!identifiers.Add(identifier)) throw new InvalidDataException();
            keys.Add(new(identifier, new FAesKey(Key((string?)entry["key"]))));
        }
        return keys;
    }

    public static string Segment(string value)
    {
        if (value.Length is < 1 or > 256 || value is "." or ".." || value.Any(c => !char.IsAsciiLetterOrDigit(c) && c is not ('_' or '-')))
            throw new InvalidDataException();
        return value;
    }

    // An absolute, existing .utoc that is not a link, with its .ucas beside it.
    public static string Container(string? value)
    {
        if (value is null || value.Length > 1024 || !Path.IsPathFullyQualified(value)
            || !value.EndsWith(".utoc", StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        var cas = Path.ChangeExtension(value, ".ucas");
        foreach (var file in new[] { value, cas })
        {
            var info = new FileInfo(file);
            if (!info.Exists || info.Attributes.HasFlag(FileAttributes.ReparsePoint) || info.LinkTarget is not null) throw new InvalidDataException();
        }
        return value;
    }

    public static string Package(string? value)
    {
        if (value is null || value.Length > 1024 || !value.StartsWith(VirtualPrefix, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        foreach (var segment in value.Split('/')) Segment(segment);
        return value;
    }

    // A relative folder below the game root, written with '/' between safe segments.
    public static string Folder(string root, string relative) =>
        Destination(root, Path.Combine([Path.GetFullPath(root), .. relative.Split('/').Select(Segment)]));

    // An archive game's layout request: a CUE4Parse game version, the content root that maps to the virtual
    // namespace, one to eight archive folders below the game root (the first is required at mount time),
    // whether their subfolders are searched, and an optional mappings file.
    public static GameLayout ArchiveLayout(string root, JObject request)
    {
        var engine = (string?)request["engine"];
        if (engine is null || !engine.StartsWith("GAME_", StringComparison.Ordinal)
            || !Enum.TryParse<EGame>(engine, false, out var version) || !Enum.IsDefined(version)) throw new InvalidDataException();
        var content = (string?)request["contentRoot"];
        if (content is null || content.Length > 256) throw new InvalidDataException();
        foreach (var segment in content.Split('/')) Segment(segment);
        var folders = request["folders"]?.ToObject<string[]>();
        if (folders is null || folders.Length is < 1 or > 8) throw new InvalidDataException();
        foreach (var folder in folders)
            if (folder is null || folder.Length > 512) throw new InvalidDataException();
            else Folder(root, folder);
        var recursion = request["recursive"] switch
        {
            JArray flags when flags.Count == folders.Length && flags.All(flag => flag.Type == JTokenType.Boolean)
                => flags.Select(flag => (bool)flag).ToArray(),
            { Type: JTokenType.Boolean } flag => Enumerable.Repeat((bool)flag, folders.Length).ToArray(),
            _ => throw new InvalidDataException()
        };
        var readSoftReferences = request["readContainerSoftReferences"];
        if (readSoftReferences is not null && readSoftReferences.Type != JTokenType.Boolean) throw new InvalidDataException();
        var trace = request["traceArchives"];
        if (trace is not null && trace.Type != JTokenType.Boolean) throw new InvalidDataException();
        var mappings = Mappings(request);
        var recursive = recursion.All(value => value);
        var subset = ArchiveProvider.ParseSubset(root, folders, recursion, request["archiveSubset"]);
        return new GameLayout("archive", root, mappings, version, content + "/", folders, recursive,
            ReadContainerSoftReferences: (bool?)readSoftReferences ?? true, ArchiveSubset: subset, TraceArchives: (bool?)trace ?? false);
    }

    public static string? Mappings(JObject request)
    {
        string? mappings = null;
        if (request["mappings"] is { Type: not JTokenType.Null } value)
        {
            mappings = (string?)value;
            if (mappings is null || !Path.IsPathFullyQualified(mappings) || !mappings.EndsWith(".usmap", StringComparison.OrdinalIgnoreCase)
                || !File.Exists(mappings)) throw new InvalidDataException();
        }
        return mappings;
    }

    public static string Destination(string root, string? value)
    {
        if (value is null) throw new InvalidDataException();
        var path = Path.GetFullPath(value);
        if (!path.StartsWith(Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException();
        return path;
    }

    private static void VerifyPathWinners()
    {
        var versions = new VersionContainer(EGame.GAME_UE5_4);
        using var mounted = new DefaultFileProvider(AppContext.BaseDirectory, SearchOption.TopDirectoryOnly,
            versions, StringComparer.OrdinalIgnoreCase);
        var info = new FileInfo(Path.Combine(AppContext.BaseDirectory, "ModViewer.GameExtract.dll"));
        const string path = "Content/Model.uasset";
        foreach (var order in new[] { 0, 2, 2, 1 })
        {
            var key = order == 2 ? path.ToUpperInvariant() : path;
            mounted.Files.AddFiles(new Dictionary<string, GameFile>(mounted.PathComparer)
            {
                [key] = new OsGameFile(info, versions)
            }, order);
        }
        var winners = GameSession.PathWinners(mounted);
        if (winners.Count != 1 || !ReferenceEquals(winners[path], mounted.Files[path]))
            throw new InvalidOperationException("Package priority differs from provider path lookup.");
    }

    private static void VerifyPackageHeaders()
    {
        // Synthetic UE5.4 summary with a non-first, wide, numbered package name.
        var path = "/Game/Actors/Model";
        var bytes = new byte[52 + 16 + 16 + 4 + 1 + path.Length * 2];
        using var writer = new BinaryWriter(new MemoryStream(bytes));
        writer.Write(0);
        writer.Write(bytes.Length);
        writer.Write(1);
        writer.Write(3);
        writer.BaseStream.Position = 52;
        writer.Write(2);
        writer.Write(1 + path.Length * 2);
        writer.BaseStream.Position = 84;
        writer.Write(new byte[] { 0, 1, 128, (byte)path.Length, 65 });
        writer.Write(System.Text.Encoding.Unicode.GetBytes(path));
        string? Read()
        {
            using var ar = new FByteArchive("sample", bytes, new VersionContainer(EGame.GAME_UE5_4));
            return GameSession.ReadZenName(ar, bytes.Length);
        }
        if (Read() != path + "_2") throw new InvalidDataException();
        bytes[87] = 255;
        if (Read() is not null) throw new InvalidDataException();
    }

    public static void Verify()
    {
        VerifyPathWinners();
        TextureUniforms.Verify();
        VerifyPackageHeaders();
        Package("Client/Content/Character/Body_01");
        Key("0x" + new string('a', 64));
        foreach (var key in new[] { "", "0x", "0x" + new string('g', 64), new string('a', 66), "0x" + new string('a', 63) })
        {
            try { Key(key); } catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Malformed key accepted.");
        }
        var nte = GameLayout.Nte("content", "mappings.usmap");
        if (nte.Virtual("HT/Content/Characters/A") != "Client/Content/Characters/A" || nte.Real("Client/Content/Characters/A") != "HT/Content/Characters/A")
            throw new InvalidOperationException("Package namespace mapping is inconsistent.");
        foreach (var path in new[] { "../outside", "Client/Content/../outside", "Client/Content/a\\b", "Client/Content//a", "Client/Content/a:stream" })
        {
            try { Package(path); } catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Unsafe package accepted.");
        }
        foreach (var path in new[] { "relative.utoc", Path.Combine(Path.GetTempPath(), "missing-contract.utoc"), Path.Combine(Path.GetTempPath(), "other.pak") })
        {
            try { Container(path); } catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Unsafe container accepted.");
        }
        var root = Path.Combine(Path.GetTempPath(), "extract-contract");
        var userKeys = new JObject
        {
            ["key"] = "0x" + new string('a', 64),
            ["dynamicKeys"] = new JArray(new JObject
            {
                ["guid"] = "0123456789abcdef0123456789abcdef",
                ["key"] = "0x" + new string('b', 64)
            })
        };
        if (UserKeys(userKeys, true).Count != 2) throw new InvalidOperationException("Archive key list is inconsistent.");
        try
        {
            UserKeys(userKeys, false);
            throw new InvalidOperationException("Dynamic archive keys were accepted outside archive mode.");
        }
        catch (InvalidDataException) { }
        var archive = ArchiveLayout(root, JObject.Parse("""{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["Game/Content/Paks","Game/Saved/Paks"],"recursive":true,"mappings":null}"""));
        if (archive.Virtual("Game/Content/Characters/A") != "Client/Content/Characters/A" || !archive.Configured || archive.Mappings is not null)
            throw new InvalidOperationException("Archive layout mapping is inconsistent.");
        foreach (var bad in new[] {
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["Paks"],"recursive":[false,true]}""",
            """{"engine":"UE5_4","contentRoot":"Game/Content","folders":["Paks"],"recursive":true}""",
            """{"engine":"GAME_UE5_4","contentRoot":"../Content","folders":["Paks"],"recursive":true}""",
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["../Paks"],"recursive":true}""",
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["C:/Paks"],"recursive":true}""",
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":[],"recursive":true}""",
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["Paks"]}""",
            """{"engine":"GAME_UE5_4","contentRoot":"Game/Content","folders":["Paks"],"recursive":true,"mappings":"relative.usmap"}""" })
        {
            try { ArchiveLayout(root, JObject.Parse(bad)); } catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Unsafe archive layout accepted.");
        }
        Destination(root, Path.Combine(root, "output", "mesh.json"));
        foreach (var path in new[] { root + "-sibling", Path.Combine(root, "..", "outside") })
        {
            try { Destination(root, path); } catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Output escaped staging.");
        }
    }
}
