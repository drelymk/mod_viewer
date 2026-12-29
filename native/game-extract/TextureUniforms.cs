using System.Buffers.Binary;
using System.Text;
using CUE4Parse.UE4.Assets.Readers;
using CUE4Parse.UE4.Versions;

namespace ModViewer.GameExtract;

// The material export supplies exact boundaries. Read the shared UE5 frozen image
// headers and name patches without loading mesh shaders, preshaders or GPU code.
internal static class TextureUniforms
{
    private const int MaxMaps = 16;
    private const int MaxParameters = 512;

    public static string[][] Read(FAssetArchive archive, long end)
    {
        var size = end - archive.Position;
        if (archive.Game is not (EGame.GAME_NevernessToEverness or EGame.GAME_UE5_4)
            || size is < 12 or > 16 * 1024 * 1024 || end > archive.Length) return [];
        try
        {
            return Decode(archive.ReadBytes((int)size), archive.Game >= EGame.GAME_UE5_6);
        }
        catch (Exception error) when (error is InvalidDataException or ArgumentException or OverflowException or IOException)
        {
            // A partial map set cannot establish absence in every quality level.
            return [];
        }
    }

    private ref struct Cursor(ReadOnlySpan<byte> bytes)
    {
        private ReadOnlySpan<byte> remaining = bytes;

        public ReadOnlySpan<byte> Take(int length)
        {
            var data = remaining[..length];
            remaining = remaining[length..];
            return data;
        }

        public int Int() => BinaryPrimitives.ReadInt32LittleEndian(Take(4));

        public int Count(int limit)
        {
            var count = Int();
            if (count < 0 || count > limit) throw new InvalidDataException();
            return count;
        }

        public string Name()
        {
            var length = Int();
            if (length is 0 or < -512 or > 1024) throw new InvalidDataException();
            var data = Take(length < 0 ? -2 * length : length);
            var name = (length < 0 ? Encoding.Unicode : Encoding.UTF8).GetString(data);
            if (!name.EndsWith('\0') || name.AsSpan(..^1).Contains('\0')) throw new InvalidDataException();
            Take(4); // Serialized name hashes
            return name[..^1];
        }
    }

    internal static string[][] Decode(ReadOnlySpan<byte> data, bool evaluations)
    {
        var input = new Cursor(data);
        var count = input.Count(MaxMaps);
        var names = new string[input.Count(32768)];
        for (var i = 0; i < names.Length; i++) names[i] = input.Name();
        if (input.Int() != count || count == 0) throw new InvalidDataException();
        var offsets = new int[count + 1];
        for (var i = 0; i < count; i++)
        {
            offsets[i] = input.Count(data.Length);
            input.Take(2); // Feature level and quality
        }
        offsets[count] = input.Count(data.Length);
        var maps = input.Take(offsets[count]);
        var result = new string[count][];
        for (var i = 0; i < count; i++)
            result[i] = Parameters(maps[offsets[i]..offsets[i + 1]], names, evaluations);
        return result;
    }

    private static string[] Parameters(ReadOnlySpan<byte> data, string[] names, bool evaluations)
    {
        var input = new Cursor(data);
        if (input.Int() != 1 || input.Int() != 1) throw new InvalidDataException();
        input.Take(1 + 4 + 20 + 8 + 8); // Shader map ID and frozen layout
        var image = input.Take(input.Count(data.Length));
        input.Take(input.Count(32768) * 32); // Name, saved size and SHA for each type dependency
        var types = input.Count(32768);
        var factories = input.Count(32768);
        input.Take((types + factories) * 8);
        var tables = input.Count(32768);
        var scripts = input.Count(32768);
        var minimal = input.Count(32768);
        for (var i = 0; i < tables; i++)
        {
            input.Take(8);
            input.Take(input.Count(65536) * 8);
        }
        var patches = new Dictionary<int, (string Name, int Width)>();
        for (var i = 0; i < scripts + minimal; i++)
        {
            var index = input.Count(names.Length - 1);
            var number = input.Count(int.MaxValue);
            var count = input.Count(65536);
            if (patches.Count + count > 65536) throw new InvalidDataException();
            var name = number == 0 ? names[index] : $"{names[index]}_{number - 1}";
            for (var j = 0; j < count; j++)
            {
                var at = input.Count(image.Length - 8);
                if (!patches.TryAdd(at, (name, i < scripts ? 12 : 8)))
                    throw new InvalidDataException();
            }
        }
        return GlobalTextures(image, patches, evaluations);
    }

    private static string[] GlobalTextures(ReadOnlySpan<byte> image, Dictionary<int, (string Name, int Width)> patches, bool evaluations)
    {
        // FShaderMapContent has a hash table, four arrays and the platform FName.
        const int platform = 24 + 4 * 16;
        if (!patches.TryGetValue(platform, out var target) || target.Name is not ("PCD3D_SM5" or "PCD3D_SM6"))
            throw new InvalidDataException();
        // Mesh maps, optional 5.6 evaluations, preshader headers, fields, numeric parameters.
        var header = platform + target.Width + (evaluations ? 5 : 4) * 16;
        var array = new Cursor(image[header..]);
        var offset = BinaryPrimitives.ReadInt64LittleEndian(array.Take(8)) >> 24;
        var count = array.Count(MaxParameters);
        if (array.Int() != count || (count > 0 && offset < 16)) throw new InvalidDataException();
        var at = checked(header + (int)offset);
        var result = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (var i = 0; i < count; i++)
        {
            // An unnamed texture has an unpatched 12-byte FName in the frozen image.
            if (!patches.TryGetValue(at, out var parameter)) parameter = ("None", 12);
            var info = image.Slice(at + parameter.Width, 16);
            var index = BinaryPrimitives.ReadInt32LittleEndian(info);
            if (info[4] > 2 || index < -1) throw new InvalidDataException();
            if (index == -1 && info[4] == 2 && parameter.Name.Length > 0 && parameter.Name != "None")
                result.Add(parameter.Name);
            at += parameter.Width + 16;
        }
        return result.Order(StringComparer.OrdinalIgnoreCase).ToArray();
    }

    internal static void Verify()
    {
        // Synthetic frozen images exercise both layouts, an unnamed texture and a layer.
        foreach (var evaluations in new[] { false, true })
        {
            var image = new byte[512];
            var header = evaluations ? 176 : 160;
            var names = new Dictionary<int, (string, int)>
            {
                [88] = ("PCD3D_SM5", 8),
                [284] = ("Color", 12),
                [312] = ("Layer", 12)
            };
            BinaryPrimitives.WriteInt64LittleEndian(image.AsSpan(header), ((256L - header) << 24) | 1);
            BinaryPrimitives.WriteInt32LittleEndian(image.AsSpan(header + 8), 3);
            BinaryPrimitives.WriteInt32LittleEndian(image.AsSpan(header + 12), 3);
            BinaryPrimitives.WriteInt32LittleEndian(image.AsSpan(296), -1);
            image[300] = 2;
            if (GlobalTextures(image, names, evaluations) is not ["Color"]) throw new InvalidOperationException();
            image[header + 8] = 4;
            try { GlobalTextures(image, names, evaluations); }
            catch (InvalidDataException) { continue; }
            throw new InvalidOperationException("Invalid texture table accepted.");
        }
    }
}
