"""Decompile a .NET assembly to C# files: python export.py ASSEMBLY OUTPUT_FOLDER"""
import ctypes
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, out = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(sys.argv[2]).resolve()
    if not source.is_file():
        sys.exit(f"File not found: {source}")
    if out.exists() and any(out.iterdir()):
        sys.exit(f"Output folder is not empty: {out}")
    # ILSpy ships its own .NET runtime, so start Export.dll on that one.
    host = ctypes.CDLL(str(HERE / "hostfxr.dll"))
    exe, app = str(HERE / "Export.exe"), str(HERE / "Export.dll")
    argv = (ctypes.c_wchar_p * 3)(exe, str(source), str(out))
    code = host.hostfxr_main_startupinfo(3, argv, ctypes.c_wchar_p(exe), ctypes.c_wchar_p(str(HERE)), ctypes.c_wchar_p(app))
    sys.exit(code & 0xFF if code else 0)


if __name__ == "__main__":
    main()
