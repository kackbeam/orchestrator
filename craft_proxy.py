"""Craft Anything for the workers: a stdio MCP server that only passes reading tools through.

  python craft_proxy.py PROJECT_FOLDER

craft-anything-cli has about 250 tools, and even with --restricted some of them write files anywhere
or change its own settings. An MCP server runs outside the worker's sandbox, so the worker only gets
the tools in ALLOWED, and only for files inside the project folder. A short list also saves tokens:
the tool descriptions are sent with every model call.
"""
import json, os, shutil, subprocess, sys, threading
from pathlib import Path

NAME = "craft"      # the server's name in dsh and Claude Code: tools are called mcp__craft__...
ALLOWED = (
    "core_target_open", "core_target_triage", "core_overview_show", "core_feature_find", "core_text_read",
    "core_evidence_browse", "core_archive_show", "native_functions_search", "native_strings_find",
    "native_function_study", "native_function_pseudocode", "native_xrefs_list", "native_call_graph_show",
)
METHODS = ("initialize", "ping", "tools/list", "tools/call")


def find_cli():
    """Path of craft-anything-cli, or None when it is not installed."""
    installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Craft Anything" / "craft-anything-cli.exe"
    return shutil.which("craft-anything-cli") or (str(installed) if installed.is_file() else None)


def server_command(project):
    """Program and arguments that start this filter for one project."""
    return sys.executable, [str(Path(__file__).resolve()), str(Path(project).resolve())]


def dsh_patch(project):
    """dsh --patch overlay with the filter as an MCP server. JSON strings are valid YAML."""
    exe, args = server_command(project)
    return ("- insert:\n    - id: mcp-craft\n      name: \"@deepseek-ai/dsh-mcp-client\"\n      config:\n"
            f"        serverName: {NAME}\n        transport: stdio\n        command: {json.dumps(exe)}\n"
            f"        args: {json.dumps(args)}\n        toolCallTimeoutMs: 300000\n        startupTimeoutMs: 60000\n")


def claude_config(project):
    """Value for Claude Code's --mcp-config."""
    exe, args = server_command(project)
    return json.dumps({"mcpServers": {NAME: {"type": "stdio", "command": exe, "args": args}}})


def outside(value, root, key=""):
    """The first path in a tool's arguments that is not inside root, or None."""
    if isinstance(value, dict):
        return next((bad for k, v in value.items() if (bad := outside(v, root, k))), None)
    if isinstance(value, list):
        return next((bad for v in value if (bad := outside(v, root, key))), None)
    if not isinstance(value, str) or not value:
        return None
    path_key = any(w in str(key).lower() for w in ("path", "file", "dir", "folder"))
    searched = str(key).lower() in ("pattern", "query", "text")     # "../" can be what is searched for
    climbs = not searched and ".." in value.replace("\\", "/").split("/")
    if not (path_key or climbs or Path(value).is_absolute()):
        return None     # a search text, an address or an id
    try:
        return None if (root / value).resolve().is_relative_to(root) else value
    except (OSError, ValueError):
        return value


def refusal(msg, root):
    """Why a message from the worker is not passed on, or None when it is."""
    method, params = msg.get("method"), msg.get("params") or {}
    if method is None or method.startswith("notifications/"):
        return None
    if method not in METHODS:
        return f"Not available: {method}"
    if method == "tools/call":
        if params.get("name") not in ALLOWED:
            return f"Tool not available: {params.get('name')}"
        bad = outside(params.get("arguments") or {}, root)
        if bad:
            return f"Only files inside the project folder can be read: {bad}"
    return None


def absolute_path(msg, root):
    """Craft Anything wants absolute paths; the worker often writes them relative to the project."""
    args = (msg.get("params") or {}).get("arguments")
    if msg.get("method") == "tools/call" and isinstance(args, dict) and isinstance(args.get("path"), str) and args["path"]:
        args["path"] = str((root / args["path"]).resolve())
    return msg


def main(project):
    root, cli = Path(project).resolve(), find_cli()
    if not cli:
        sys.exit("craft-anything-cli is not installed")
    child = subprocess.Popen([cli, "mcp", "--restricted", "--deep", "--all-tools"], cwd=root,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    lock, listing = threading.Lock(), set()

    def reply(msg):
        with lock:
            sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()

    def from_server():
        for line in child.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") in listing and isinstance(msg.get("result"), dict):
                listing.discard(msg["id"])
                msg["result"]["tools"] = [t for t in msg["result"].get("tools", []) if t.get("name") in ALLOWED]
            reply(msg)

    reader = threading.Thread(target=from_server, daemon=True)
    reader.start()
    for line in sys.stdin.buffer:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue    # a batch would slip past the checks below
        no = refusal(msg, root)
        if no:
            if "id" in msg:
                reply({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": no}})
            continue
        if msg.get("method") == "tools/list":
            listing.add(msg.get("id"))
        child.stdin.write(json.dumps(absolute_path(msg, root)).encode("utf-8") + b"\n")
        child.stdin.flush()
    child.stdin.close()
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        child.kill()
    reader.join(5)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        sys.exit(__doc__)
    main(sys.argv[1])
