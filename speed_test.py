"""Separate speed test: streams the same prompt to each model 3 times and reports tokens per second.

Only measures speed. No tools, no grading. Results: bench/speed_results.jsonl (one line per run),
summary printed at the end. Run:  python speed_test.py [--runs 3] [--models a,b] [--local]
"""
import argparse, json, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from orch_common import cloud_config, provider_headers, CLOUD_MODELS, FREE_PROVIDERS, AGY_SPEED  # noqa: E402
import strata_server  # noqa: E402

RESULTS = HERE / "bench" / "speed_results.jsonl"
PROMPT = ("Skriv en lang, sammenhængende forklaring på dansk om, hvordan en vandkedel fungerer. "
          "Ingen punktlister, ingen overskrifter. Skriv så meget du kan, mindst 500 ord.")
MAX_TOKENS = 600
TIMEOUT = 90   # no data for this long = the model does not answer


def stream_chat(base, key, model, hidden=False, provider=""):
    """`hidden`: the model thinks without streaming it (Gemini), so its thinking gets room and is not counted."""
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": PROMPT}],
                       "max_tokens": MAX_TOKENS * (5 if hidden else 1), "stream": True,
                       **({"reasoning_effort": "low"} if hidden else {}),
                       "stream_options": {"include_usage": True}}).encode()
    req = urllib.request.Request(base + "/chat/completions", body,
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {key}", **provider_headers(provider)})
    t0 = time.time(); first = None; last = None; chunks = 0; usage = None; chars = 0
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
                continue
            ev = json.loads(line[5:])
            if ev.get("usage"):
                usage = ev["usage"]
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or {}
                chars += len(d.get("content") or "")
                if d.get("content") or d.get("reasoning_content") or d.get("reasoning"):
                    now = time.time()
                    first = first or now
                    last = now
                    chunks += 1
    n = chars // 4 if hidden else (usage or {}).get("completion_tokens") or chunks   # about 4 characters per token
    gen = (last - first) if (first and last) else 0
    return {"t_first": round((first or t0) - t0, 2), "gen_s": round(gen, 2), "tokens": n,
            "tps": round(n / gen, 1) if gen > 0 and n else None,
            "reasoning": bool((usage or {}).get("completion_tokens_details", {}).get("reasoning_tokens"))}


AGY_DIR = HERE / "bench" / "agy-speed"   # an empty folder: agy takes the folder it runs in as its workspace
AGY_TIMEOUT = 180


def agy_exe():
    """The command that starts agy, or None when it is not installed. Tests replace it with a stub."""
    exe = shutil.which("agy")
    return [exe] if exe else None


def agy_chat(name):
    """One answer from Google Antigravity's CLI (`agy`) with this model, on the user's Google account. agy streams the text in
    pieces and ends with its own token count: the written tokens (output minus thinking) over the time from the first piece to
    the last. The time to the first piece includes agy's start and its thinking."""
    exe = agy_exe()
    if not exe:
        raise RuntimeError("agy findes ikke i PATH (Antigravity er ikke installeret)")
    AGY_DIR.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}   # agy uses the Google sign-in, not keys
    cmd = exe + ["--model", name, "--output-format", "stream-json", "--print-timeout", f"{AGY_TIMEOUT}s",
                 "-p", "Brug ingen værktøjer. " + PROMPT]
    t0 = time.time(); first = last = None; chars = 0; result = {}; error = ""
    p = subprocess.Popen(cmd, cwd=AGY_DIR, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace")
    try:
        for line in p.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            su = e.get("step_update") or {}
            if su.get("step_type") == "agent_response" and su.get("text_delta"):
                now = time.time()
                first = first or now
                last = now
                chars += len(su["text_delta"])
            elif e.get("event") == "result":
                result = e.get("result") or {}
            elif e.get("event") == "error":
                error = str((e.get("error") or {}).get("message") if isinstance(e.get("error"), dict) else e.get("error"))
        p.wait(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
    if error or (result and result.get("status") not in (None, "SUCCESS")) or not first:
        raise RuntimeError(error or result.get("error") or f"intet svar fra agy (status {result.get('status') or 'ukendt'})")
    u = result.get("usage") or {}
    n = max(0, (u.get("output_tokens") or 0) - (u.get("thinking_tokens") or 0)) or chars // 4
    gen = last - first
    return {"t_first": round(first - t0, 2), "gen_s": round(gen, 2), "tokens": n,
            "tps": round(n / gen, 1) if gen > 0 and n else None, "reasoning": bool(u.get("thinking_tokens"))}


def local_chat(model):
    strata_server.release()   # otherwise the model does not fit on the graphics card
    body = json.dumps({"model": model, "stream": False, "options": {"num_predict": MAX_TOKENS},
                       "messages": [{"role": "user", "content": PROMPT}]}).encode()
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.loads(r.read())
    n = out.get("eval_count") or 0
    dur = (out.get("eval_duration") or 0) / 1e9
    return {"t_first": round((out.get("prompt_eval_duration") or 0) / 1e9, 2), "gen_s": round(dur, 2),
            "tokens": n, "tps": round(n / dur, 1) if dur else None, "reasoning": False}


def targets(only):
    t = []
    ds = cloud_config("deepseek")
    t.append(("DeepSeek (sky)", "deepseek-flash", lambda m: stream_chat(ds["base_url"], ds["key"], m)))
    for p in FREE_PROVIDERS:
        c = cloud_config(p)
        if p != "nvidia" and not c["key"]:
            continue   # no key, so nothing to measure
        for m in CLOUD_MODELS[p]:
            t.append((c["label"], m, lambda m_, m=m, c=c: stream_chat(c["base_url"], c["key"], m, c["provider"] == "gemini", c["provider"])))
    for slug, name in AGY_SPEED:   # Antigravity: its own models on the Google account (not the Gemini API key above)
        t.append(("Antigravity", slug, lambda m_, name=name: agy_chat(name)))
    return [x for x in t if not only or x[1] in only]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--models", default="")
    ap.add_argument("--local", action="store_true", help="also test the local Qwen via Ollama")
    ap.add_argument("--local-model", default="qwen4-35b-64k:latest", help="which Ollama model --local uses")
    args = ap.parse_args()
    only = [m for m in args.models.split(",") if m]
    jobs = targets(only)
    if args.local:
        jobs.append(("Lokal (Ollama)", args.local_model, local_chat))
    RESULTS.parent.mkdir(exist_ok=True)
    print(f"Hastighedstest: {len(jobs)} modeller x {args.runs} kørsler, max {MAX_TOKENS} tokens", flush=True)
    summary = {}
    for label, model, fn in jobs:
        print(f"  {model}: tester …", flush=True)
        for i in range(1, args.runs + 1):
            try:
                res = fn(model)
                row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "provider": label, "model": model,
                       "run": i, **res}
            except Exception as e:
                why = str(e)
                if hasattr(e, "read"):   # HTTPError: the body says why (e.g. NVIDIA's "DEGRADED function")
                    try:
                        why += ": " + e.read().decode("utf-8", "replace")[:200]
                    except Exception:
                        pass
                row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "provider": label, "model": model,
                       "run": i, "error": why[:300], "tps": None}
            with RESULTS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"  {model} #{i}: {row.get('tps')} tok/s, {row.get('tokens')} tokens"
                  + (f" · fejl: {row['error']}" if row.get("error") else ""), flush=True)
            if row.get("tps"):
                summary.setdefault((label, model), []).append(row["tps"])
            elif row.get("error"):   # a model that fails once is skipped, so a dead endpoint costs 90 s, not 15 min
                print(f"  {model}: springer de øvrige kørsler over", flush=True)
                break
    print("\nGennemsnit (tok/s):")
    for (label, model), v in sorted(summary.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
        print(f"  {sum(v)/len(v):6.1f}  {label} · {model}  ({len(v)} kørsler)")


if __name__ == "__main__":
    main()
