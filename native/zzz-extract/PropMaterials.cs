using AnimeStudio;

namespace ModViewer.ZzzExtract;

// One lookup per bundle callback. The manager clears and reuses its file list.
// Negative indices explicitly mark duplicate CAB names and PathIDs.
internal sealed class BundleLookup
{
    private readonly Dictionary<string, int> cabs = new(StringComparer.Ordinal);
    private readonly Dictionary<SerializedFile, int> ordinals = new();
    private readonly Dictionary<SerializedFile, Dictionary<long, int>> objects = new();
    private readonly IReadOnlyList<SerializedFile> files;

    internal BundleLookup(IReadOnlyList<SerializedFile> files)
    {
        this.files = files;
        for (int i = 0; i < files.Count; i++)
        {
            ordinals.TryAdd(files[i], i);
            if (!cabs.TryAdd(files[i].fileName, i)) cabs[files[i].fileName] = -1;
        }
    }

    internal int Ordinal(SerializedFile file) => ordinals[file];
    internal SerializedFile? File(string cab) => cabs.TryGetValue(cab, out var i) && i >= 0 ? files[i] : null;

    internal ObjectInfo? Find(SerializedFile file, long pathId)
    {
        if (!objects.TryGetValue(file, out var ids))
        {
            objects[file] = ids = new();
            int index = 0;
            foreach (var obj in file.m_Objects)
                if (!ids.TryAdd(obj.m_PathID, index++)) ids[obj.m_PathID] = -1;
        }
        return ids.TryGetValue(pathId, out var i) && i >= 0 ? file.m_Objects[i] : null;
    }
}

// Texture slots of uncaptured props (weapons). Pointers resolve only inside the loaded
// bundle; external ones stay descriptors for the metadata index to locate.
internal static class PropMaterials
{
    private static string Cab<T>(SerializedFile owner, PPtr<T> pointer) where T : AnimeStudio.Object
    {
        if (pointer.m_FileID < 0 || pointer.m_FileID > owner.m_Externals.Count) throw new InvalidDataException();
        return pointer.m_FileID == 0 ? owner.fileName : owner.m_Externals[pointer.m_FileID - 1].fileName;
    }

    private static object Reference<T>(SerializedFile owner, PPtr<T> pointer, BundleLookup lookup)
        where T : AnimeStudio.Object
    {
        string cab = Cab(owner, pointer);
        if (lookup.File(cab) is { } file)
            return new { cab, path_id = pointer.m_PathID, file_ordinal = lookup.Ordinal(file), offset = file.offset };
        return new { cab, path_id = pointer.m_PathID };
    }

    internal static object Renderer(Renderer renderer, BundleLookup lookup, Game game)
    {
        if (renderer.m_Materials.Count > 64) throw new InvalidDataException();
        var visible = Visible(renderer, game, lookup, out var animator);
        return new
        {
            materials = renderer.m_Materials.Select(pointer =>
            {
                var reference = Reference(renderer.assetsFile, pointer, lookup);
                var file = lookup.File(Cab(renderer.assetsFile, pointer));
                if (pointer.m_PathID == 0 || file is null) return (object)new { pointer = reference };
                var obj = lookup.Find(file, pointer.m_PathID);
                if (obj is null || (ClassIDType)obj.classID != ClassIDType.Material) throw new InvalidDataException();
                return Describe(new Material(new ObjectReader(file.reader, file, obj, game)), lookup, reference);
            }).ToArray(),
            visible,
            // The Animator the prefab's renderer belongs to: its GameObject name and controller.
            animator = game.Type == GameType.GI ? null : animator
        };
    }

    // Whether the prefab draws the renderer by default: it is enabled and its GameObject and
    // every ancestor up to and including the Animator's are active. Null when the renderer or
    // a GameObject's serialized layout does not prove those flags (each must be consumed exactly).
    private static bool? Visible(Renderer renderer, Game game, BundleLookup lookup, out object? animator)
    {
        animator = null;
        if (renderer.m_Enabled is not bool enabled) return null;
        var file = renderer.assetsFile;
        T? Read<T>(long pathId, ClassIDType kind, Func<ObjectReader, T> create) where T : class
        {
            var obj = lookup.Find(file, pathId);
            if (pathId == 0 || obj is null || (ClassIDType)obj.classID != kind) return null;
            return create(new ObjectReader(file.reader, file, obj, game));
        }
        if (renderer.m_GameObject.m_FileID != 0) return null;
        long node = renderer.m_GameObject.m_PathID;
        bool active = true;
        var seen = new HashSet<long>();
        for (int depth = 0; depth < 128; depth++)
        {
            if (!seen.Add(node)) return null;
            bool? flag = null;
            var gameObject = Read(node, ClassIDType.GameObject, reader =>
            {
                var value = new GameObject(reader);
                _ = reader.ReadUInt16(); // m_Tag
                bool isActive = reader.ReadBoolean();
                // Genshin omits the trailing alignment of the last field.
                if (reader.BytesLeft() > 0) reader.AlignStream();
                if (reader.BytesLeft() == 0) flag = isActive;
                return value;
            });
            if (gameObject is null || flag is not bool nodeActive) return null;
            active &= nodeActive;
            var components = gameObject.m_Components.Where(p => p.m_FileID == 0)
                .Select(p => lookup.Find(file, p.m_PathID)).ToArray();
            if (components.Length != gameObject.m_Components.Count || components.Any(o => o is null)) return null;
            // A legacy Animation component roots a prefab like an Animator does.
            var animators = components.Where(o => (ClassIDType)o!.classID is ClassIDType.Animator or ClassIDType.Animation).ToArray();
            if (animators.Length > 0)
            {
                // ZZZ props learn which controller plays each prefab; an Animator layout the
                // reader does not prove leaves it unknown and the visibility answer unchanged.
                if (animators.Length == 1 && game.Type != GameType.GI && (ClassIDType)animators[0]!.classID == ClassIDType.Animator)
                {
                    try
                    {
                        var component = Read(animators[0]!.m_PathID, ClassIDType.Animator, reader => new Animator(reader));
                        if (component is not null)
                            animator = new { name = gameObject.m_Name, controller = Reference(file, component.m_Controller, lookup) };
                    }
                    catch (Exception error) when (error is InvalidDataException or IOException or ArgumentException
                        or IndexOutOfRangeException or EndOfStreamException)
                    {
                        animator = null;
                    }
                }
                return enabled && active;
            }
            var transforms = components.Where(o => (ClassIDType)o!.classID == ClassIDType.Transform).ToArray();
            if (transforms.Length != 1) return null;
            var transform = Read(transforms[0]!.m_PathID, ClassIDType.Transform, reader => new Transform(reader));
            if (transform is null || transform.m_Father.m_FileID != 0) return null;
            var parent = Read(transform.m_Father.m_PathID, ClassIDType.Transform, reader => new Transform(reader));
            if (parent is null || parent.m_GameObject.m_FileID != 0) return null;
            node = parent.m_GameObject.m_PathID;
        }
        return null;
    }

    // Distinct serialized files a renderer's materials live in (null pointers excluded).
    internal static string[] MaterialFiles(Renderer renderer)
    {
        if (renderer.m_Materials.Count > 64) throw new InvalidDataException();
        return renderer.m_Materials.Where(pointer => pointer.m_PathID != 0)
            .Select(pointer => Cab(renderer.assetsFile, pointer)).Distinct().ToArray();
    }

    // Distinct serialized files a material's textures live in, or null when the material
    // cannot be read; scans must not fail on materials no character uses.
    internal static string[]? TextureFiles(ObjectReader reader)
    {
        try
        {
            var material = new Material(reader);
            var textures = material.m_SavedProperties.m_TexEnvs;
            if (textures.Count > 256) return null;
            return textures.Where(entry => entry.Value.m_Texture.m_PathID != 0)
                .Select(entry => Cab(material.assetsFile, entry.Value.m_Texture)).Distinct().ToArray();
        }
        catch (Exception)
        {
            return null;
        }
    }

    internal static object Describe(Material material, BundleLookup lookup, object? pointer = null)
    {
        var textures = material.m_SavedProperties.m_TexEnvs;
        if (textures.Count > 256) throw new InvalidDataException();
        var floats = material.m_SavedProperties.m_Floats;
        if (floats.Count > 1024) throw new InvalidDataException();
        return new
        {
            pointer,
            name = material.m_Name,
            // Keep the complete finite color table.  GIMI's shadow, stocking and
            // shining controls are ordinary serialized colors rather than a
            // special prefix, and dropping them here would make agreement look
            // like missing evidence.  The reader still bounds the table above.
            colors = material.m_SavedProperties.m_Colors
                .GroupBy(e => e.Key).Where(g => g.Count() == 1)
                .Select(g => g.First()).Select(e => new
                {
                    e.Key,
                    Values = new[] { e.Value.R, e.Value.G, e.Value.B, e.Value.A }
                }).Where(e => e.Values.All(float.IsFinite)).ToDictionary(e => e.Key, e => e.Values),
            transforms = textures.GroupBy(e => e.Key).Where(g => g.Count() == 1)
                .Select(g => g.First()).Select(e => new
                {
                    e.Key,
                    Values = new[] { e.Value.m_Scale.X, e.Value.m_Scale.Y, e.Value.m_Offset.X, e.Value.m_Offset.Y }
                }).Where(e => e.Values.All(float.IsFinite)).ToDictionary(e => e.Key, e => e.Values),
            // Float properties by name (the first value wins); a non-finite value is left out.
            floats = floats.Where(entry => float.IsFinite(entry.Value))
                .GroupBy(entry => entry.Key).ToDictionary(group => group.Key, group => group.First().Value),
            textures = textures.Where(entry => entry.Value.m_Texture.m_PathID != 0).Select(entry => new
            {
                name = entry.Key,
                texture = Reference(material.assetsFile, entry.Value.m_Texture, lookup)
            })
        };
    }

    // Raw image bytes (all mips, as stored) go to a work file; the caller keeps the top mip.
    internal static object Texture(Texture2D texture, string work, int id)
    {
        if (texture.m_Width is < 1 or > 16384 || texture.m_Height is < 1 or > 16384) throw new InvalidDataException();
        var data = texture.image_data.GetData();
        if (data.Length is < 1 or > 256 * 1024 * 1024) throw new InvalidDataException();
        string file = $"texture-{id}.bin";
        File.WriteAllBytes(Path.Combine(work, file), data);
        return new { width = texture.m_Width, height = texture.m_Height, format = (int)texture.m_TextureFormat, file };
    }
}
