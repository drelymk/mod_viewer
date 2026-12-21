using CUE4Parse.FileProvider;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.UE4.Assets;
using CUE4Parse.UE4.Versions;
using CUE4Parse.UE4.VirtualFileSystem;
using Newtonsoft.Json.Linq;

namespace ModViewer.GameExtract;

// Index builds trace full mounts. Asset builds register only the indexed containers.
internal sealed class ArchiveProvider(DirectoryInfo directory, DirectoryInfo[] extra, SearchOption search,
    VersionContainer versions, string[]? subset, bool trace)
    : DefaultFileProvider(directory, extra, search, versions, StringComparer.OrdinalIgnoreCase)
{
    private readonly HashSet<string> used = new(StringComparer.OrdinalIgnoreCase);

    public override void Initialize()
    {
        if (subset is null) base.Initialize();
        else foreach (var archive in subset) RegisterVfs(archive);
    }

    public string[] UsedArchives(string root, bool reset)
    {
        lock (used)
        {
            var paths = used.Select(path => Path.GetRelativePath(root, path).Replace('\\', '/'))
                .Order(StringComparer.OrdinalIgnoreCase).ToArray();
            if (reset) used.Clear();
            return paths;
        }
    }

    public override IPackage LoadPackage(GameFile file)
    {
        Record(file);
        return base.LoadPackage(file);
    }

    public override Task<IPackage> LoadPackageAsync(GameFile file)
    {
        Record(file);
        return base.LoadPackageAsync(file);
    }

    private void Record(GameFile file)
    {
        if (!trace) return;
        Files.FindPayloads(file, out var uexp, out var ubulks, out var uptnls);
        lock (used)
            foreach (var payload in new[] { file, uexp }.Concat(ubulks).Concat(uptnls))
                if (payload is VfsEntry entry) used.Add(entry.Vfs.Path);
    }

    private static bool IsContainer(string path) => path.EndsWith(".pak", StringComparison.OrdinalIgnoreCase)
        || path.EndsWith(".utoc", StringComparison.OrdinalIgnoreCase);

    public static string[]? ParseSubset(string root, string[] folders, bool[] recursion, JToken? option)
    {
        if (option is null)
        {
            // DefaultFileProvider applies one search depth to every root. Mixed layouts need explicit containers.
            if (recursion.All(value => value == recursion[0])) return null;
            return folders.SelectMany((folder, index) =>
            {
                var directory = Contract.Folder(root, folder);
                var depth = recursion[index] ? SearchOption.AllDirectories : SearchOption.TopDirectoryOnly;
                return Directory.Exists(directory) ? Directory.EnumerateFiles(directory, "*", depth) : Enumerable.Empty<string>();
            }).Where(IsContainer).ToArray();
        }
        var paths = option is JArray ? option.ToObject<string[]>() : null;
        if (paths is null || paths.Length is < 1 or > 2048) throw new InvalidDataException();
        var result = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var relative in paths)
        {
            if (string.IsNullOrEmpty(relative) || relative.Length > 1024 || relative.Contains('\\') || relative.Contains(':')
                || relative.Split('/').Any(segment => segment is "" or "." or "..")) throw new InvalidDataException();
            if (!IsContainer(relative)) throw new InvalidDataException();
            if (!folders.Where((folder, index) => relative.StartsWith(folder + "/", StringComparison.OrdinalIgnoreCase)
                && (recursion[index] || !relative[(folder.Length + 1)..].Contains('/'))).Any()) throw new InvalidDataException();
            var file = Contract.Destination(root, Path.Combine(root, relative));
            if (!File.Exists(file) || !result.Add(file)) throw new InvalidDataException();
            for (var item = file; !item.Equals(root, StringComparison.OrdinalIgnoreCase); item = Path.GetDirectoryName(item)!)
                if (File.GetAttributes(item).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        }
        return result.ToArray();
    }
}
