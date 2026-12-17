// Viser hvor meget kontekst den nyeste dsh-session i et projekt har brugt.
// Brug:  node kontekst.mjs <projektmappe> [--watch]
// Læser ~/.dsh/sessions/<projekt>/session-*/session.v4.jsonl.zstd (kun læsning).
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";

const proj = process.argv[2];
const watch = process.argv.includes("--watch");
if (!proj) {
  console.log("Brug: node kontekst.mjs <projektmappe> [--watch]");
  process.exit(1);
}

// dsh names the folder after the project path: C:\a\b -> --C-a-b--
const key = "--" + path.resolve(proj).replace(/[:\\/ ]+/g, "-").replace(/-+$/, "") + "--";
const dir = path.join(os.homedir(), ".dsh", "sessions", key);

function newestSession() {
  const s = fs.readdirSync(dir)
    .filter((n) => n.startsWith("session-"))
    .map((n) => ({ n, t: fs.statSync(path.join(dir, n)).mtimeMs }))
    .sort((a, b) => b.t - a.t)[0];
  return s && path.join(dir, s.n, "session.v4.jsonl.zstd");
}

function report() {
  const file = newestSession();
  if (!file || !fs.existsSync(file)) return console.log("Ingen session fundet i " + dir);
  const events = zlib.zstdDecompressSync(fs.readFileSync(file)).toString()
    .split("\n").filter(Boolean)
    .map((l) => { try { return JSON.parse(l); } catch { return null; } })
    .filter(Boolean);
  const ctx = events.find((e) => e.type === "request/context")?.data || {};
  const window = ctx.contextWindow || 0;
  const msgs = events.filter((e) => e.type === "assistant/message");
  const usage = msgs.at(-1)?.data?.message?.usage || msgs.at(-1)?.data?.usage;
  // inputTokens excludes tokens served from the prompt cache; count them too.
  const used = usage ? (usage.inputTokens || 0) + (usage.cacheReadTokens || 0) + (usage.outputTokens || 0) : 0;
  const steps = events.filter((e) => e.type === "step/end").length;
  const comps = events.filter((e) => e.type === "compaction/start").length;
  const fails = events.filter((e) => e.type === "compaction/end" && e.data?.error).length;
  const last = events.at(-1);
  const pct = window ? ((100 * used) / window).toFixed(1) : "?";
  const bar = window ? "#".repeat(Math.round((30 * used) / window)).padEnd(30, ".") : "";
  const clock = (ms) => new Date(ms).toLocaleTimeString("da-DK");
  console.log(
    `[${clock(Date.now())}] ${ctx.model || "?"}  [${bar}] ${used.toLocaleString("da-DK")} / ` +
    `${window.toLocaleString("da-DK")} tokens (${pct}%)  trin ${steps}  ` +
    `kompakteringer ${comps}${fails ? ` (${fails} fejlet)` : ""}  ` +
    `seneste: ${last?.type} kl. ${last ? clock(last.time) : "?"}`
  );
}

report();
if (watch) setInterval(report, 30000);
