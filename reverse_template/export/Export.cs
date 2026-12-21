// Decompiles one .NET assembly to C# source files with ILSpy's own engine. The assembly is read, never run.
// Uses reflection, so the compiler that ships with Windows can build it.
using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;

static class Export
{
    static object Create(Type type, params object[] args)
    {
        foreach (var c in type.GetConstructors().OrderBy(x => x.GetParameters().Length))
        {
            var p = c.GetParameters();
            if (p.Length < args.Length || p.Skip(args.Length).Any(x => !x.IsOptional)) continue;
            if (args.Where((a, i) => a != null && !p[i].ParameterType.IsInstanceOfType(a)).Any()) continue;
            var all = p.Select((x, i) => i < args.Length ? args[i] : x.HasDefaultValue ? x.DefaultValue : null).ToArray();
            for (int i = 0; i < all.Length; i++)
                if (p[i].ParameterType.IsEnum && all[i] != null) all[i] = Enum.ToObject(p[i].ParameterType, all[i]);
            return c.Invoke(all);
        }
        throw new Exception("No matching constructor: " + type + "\n" + string.Join("\n", type.GetConstructors().Select(x => x.ToString())));
    }

    static int Main(string[] args)
    {
        if (args.Length != 2) { Console.Error.WriteLine("usage: export ASSEMBLY OUTPUT_FOLDER"); return 2; }
        var lib = Assembly.Load("ICSharpCode.Decompiler");
        var file = Create(lib.GetType("ICSharpCode.Decompiler.Metadata.PEFile", true), args[0]);
        var resolver = Create(lib.GetType("ICSharpCode.Decompiler.Metadata.UniversalAssemblyResolver", true), args[0], false, null);
        var type = lib.GetType("ICSharpCode.Decompiler.CSharp.ProjectDecompiler.WholeProjectDecompiler", true);
        var decompiler = Create(type, resolver);
        var run = type.GetMethods().First(m => m.Name == "DecompileProject" && m.GetParameters()[1].ParameterType == typeof(string));
        Directory.CreateDirectory(args[1]);
        run.Invoke(decompiler, new object[] { file, args[1], CancellationToken.None });
        return 0;
    }
}
