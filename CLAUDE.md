# Orchestrator — notes for a new session

Read this first when working on the orchestrator. Claude Code loads it automatically in this folder.
Personal paths and setup are in `CLAUDE.local.md` (not in git).

## What it is

A Python script that plans a project in milestones and tasks, hands each task to a coding worker,
runs the task's test, reviews the result and commits it. A web page shows it all live and on the phone.

- **Planner**: DeepSeek API (default), NVIDIA NIM, Google Gemini, Claude Code (`claude -p`, on the subscription) or a local Ollama model.
- **Worker**: `dsh` (DeepSeek Harness) with a local Ollama model (Qwen4 etc.), or a cloud worker
  (DeepSeek, NVIDIA NIM or Google Gemini through `liveproxy.py`). After N failed attempts a task can be escalated to
  Claude Code as worker (`claude_escalate`), or Claude Code does every task (`worker` = `claude`,
  model in `claude_worker_model`: `opus` or `haiku`). Then `CLOUD` is off and DeepSeek only reviews.
- **Reviews**: DeepSeek reviews new/changed tests, failed tests and whole milestones. The test review runs in the test
  bridge while the worker is at it, and can use NVIDIA, Gemini or a local model instead (`test_reviewer`).
- Each project has its own state in `<project>\.orch\` (`plan.json`, `settings.json`, `logs\`, `RUN.json`, `STOPPED.json`, `QUESTION.json`).

## Files

| File | What |
|---|---|
| `orchestrator.py` (~4.2k lines) | The run loop: planner classes, `run_worker`, test bridge, reviews, questions, cloud fallback, Claude worker. `python orchestrator.py run <project>`; subcommands `web`, `pause`, `svar`, `status`, `live`, `notify`. |
| `webview.py` (~7.2k lines) | The web page (one HTML/CSS/JS string + HTTP API). Tabs Log, Live, To-do (phone), Plan, Orchestrator, Dokumentation (computer), ⚙. `read_plan()` is cached and shared: do not change what it returns. |
| `milestone_restart.py` | "↺ Start forfra" and "⏪ Rul tilbage hertil": runs a milestone again or has it planned anew, with the files rolled back; later milestones leave the plan. |
| `project_delete.py` | "🗑 Slet" in the project list: off the list, or the folder to the Recycle Bin. `why_not()` lists folders that are never deleted. |
| `outside_work.py` | "🔍 Review og vis" in the project list: finds commits and files changed outside the orchestrator since the last run (logs + git reflog) and holds the prompt for the review of the plan. `/api/start` answers 409 until `PROJECT_REVIEW.json` is done for those changes. `python orchestrator.py run` in a terminal is not blocked. |
| `docfiles.py` | Files behind the Dokumentation tab. Only documentation can be opened. |
| `reverse.py` | "🔬 Reverse engineering": unpacks a program, picks ILSpy/jadx/Ghidra and sets up the project. |
| `amiga.py` | Amiga for `reverse.py`: reads files from `.adf` disks and rewrites 68000 programs (hunk files) as ELF for Ghidra, with names on the hardware registers. `prepareAmiga()` in `Query.java` does the Ghidra part. |
| `report_review.py` | Review af rapporter i reverse engineering-projekter: rapporten og de metoder, den nævner, sendes til test-review-modellen (`review_reports`). Finder metoderne med `members()` i `reverse_template/tests/check_report.py`. |
| `craft_proxy.py` | Craft Anything til workeren (`craft_anything`): MCP-filter, der kun lader læseværktøjerne i `ALLOWED` igennem, og kun for filer i projektmappen. MCP-servere kører uden for workerens sandkasse, så tilføj aldrig et værktøj, der skriver. |
| `worker_score.py` | Karakter (1-10) og kort review af worker-modellen efter hver milepæl; gemmes i milepælens `worker_score`. |
| `worker_lessons.py` | Lærte regler pr. worker-model: forslag ud fra det, test-reviewene sender opgaver tilbage for (må skærpe en fast regel), ellers ud fra gentagne svagheder i `worker_score`; en regel kan gælde kun opgaver om reverse engineering (`"only": "reverse"`); godkendes på Orchestrator-fanen, gemmes i `worker-lessons.json` (ikke i git) og gælder i alle projekter. |
| `orch_common.py` | Shared config: `CLOUD_MODELS`, `CLOUD_PRESETS`, `cloud_config()`. |
| `strata_server.py` | Strata (faster local server than Ollama) as worker: `start()`/`release()` make the two take turns on the graphics card, `ask()` answers local reviews while the worker is on Strata. Models in `MODELS`, chosen as `dsh_model` = `strata-…`; never downloads anything. Tests run with `ORCH_STRATA_PORT=1`, so they cannot touch a real server. |
| `liveproxy.py` | Proxy between dsh and Ollama/cloud; live text, token counts, tool-name rewriting (`shell`/`bash` → `pwsh`). It also knows dsh's subagents by their first message: their model calls are marked 🧩 in the live file, `on_agent` tells the log what they do, and calls that overlap are written one after the other. |
| `attempt_notes.py` | Overlevering til næste forsøg: rettede og læste filer, sidste kommandoer og workerens sidste ord fra det forrige forsøgs `events.jsonl` plus `git status`, uden et modelkald. |
| `bench.py`, `bench_cases.py`, `bench_cases_v2.py` | Model test (planner P1–P3, worker W1–W3, v2: W4–W6), results in `bench\results.jsonl`, queue in `bench\queue.json`. |
| `speed_test.py` | Tokens-per-second test; results in `bench\speed_results.jsonl`. |
| `watch.py` | Watcher during a model test (warns on silence / error lines, push to phone). |
| `check.py` | Syntax, page JavaScript and all tests in parallel (~15 s). `--install` makes it the pre-commit hook. |
| `docs_sync.py` | Post-commit and post-merge hooks in the main folder (nothing in a worktree): writes README/README.da/wiki updates and pushes "Docs:" commits by itself. |
| `CHANGELOG.md` | "What's new in x.y" per release. Releases are git tags `Version_1.0`, `Version_1.1`, `Version_1.2`, `Version_1.3`, `Version_1.4`, `Version_1.5`, `Version_1.6`, `Version_1.7`, `Version_1.8`. |
| `tests\` | `python -m unittest discover tests` |

`*.bak*` files are old copies (git-ignored). Ignore them.

## Settings

`<project>\.orch\settings.json`, edited from ⚙ or the header (click Planner / Worker).
Keys: `planner`, `claude_model`, `nvidia_planner_model`, `gemini_planner_model`, `planner_effort`, `worker_effort` (levels per model: `_THINK` in `orch_common.py`), `deepseek_model`, `worker`, `cloud` (`auto`/`off`/`only`),
`cloud_provider`, `cloud_model`, `dsh_model`, `cloud_max`, `claude_escalate`, `claude_worker_model`, `review_*`, `test_reviewer`, `test_review_nvidia_model`, `test_review_gemini_model`, `test_review_local_model`, `worker_timeout_min`, ...
They map to `ORCH_*` environment variables (`SETTINGS_ENV` in `orchestrator.py`).
**A saved change is picked up between tasks**: the run restarts itself (`RELOAD_EXIT`) when the settings hash changes.

## How to work on it

- **Restart the web page** after changing `webview.py`:
  `python orchestrator.py web --stop`, wait 3 s, then `python orchestrator.py web --wait` in the background.
  This does **not** stop a running project or model test.
- A change to `orchestrator.py` reaches a running project at its next task (it reloads when the code changes).
- POST requests to the web API need the header `X-Orch: 1`.
- `py_compile` can fail with "Access is denied" on `__pycache__` while the web page runs; check syntax with `ast.parse` instead.
- Verify page changes in the browser (desktop and phone width). The PC layout (columns) must stay as it is.
- Commit and push each finished change. `docs_sync.py` then documents it automatically.
- Never print or write API key values (`DEEPSEEK_API_KEY`, `NVIDIA_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`). Read them from user environment variables only.
- Stop only processes you started, by pid.

## Lessons learned (bugs we hit)

- Test commands in a plan must be real PowerShell commands, not prose ("-> OK, eller ..."). Chain with `; if ($LASTEXITCODE -ne 0) { exit 1 }`.
- `settings.json` must be written without a BOM, or it is silently ignored.
- When patching `orchestrator.py` by script, check that no class or function ends up defined twice (the last copy wins in Python).
- `subprocess.run(timeout=…)` with captured output waits for child processes on Windows. Use `run_capped()` for commands that may start other programs.
- One bad log line must not stop the page's status poll (that showed as "ingen forbindelse").
- Free NVIDIA endpoints are often slow or down (`DEGRADED`, 404 "Function not found for account", 504). The worker falls back to DeepSeek; the NVIDIA planner has a 5-minute timeout.
- Gemini signs its tool calls and refuses the next request without the signature; dsh sends it back by itself. Google rejects standard keys without a restriction, so an old key may have to be limited to the Gemini API in AI Studio.
- NVIDIA can also be up but very slow (over a minute before the first word of each call, nothing from the cache), which looks like a task that is too big. `slow_cloud()` moves the task to another model; the log line starts with 🐢.
- dsh's own events say that a subagent was started and what it answered, but not what it does. Only the live proxy sees its calls. How many may work at a time is set in the overlay (`subagent_patch`): one on the local model, three in the cloud.
- dsh from npm is not the same as dsh in the desktop app: the app carries DeepSeek's own patch of the model adapter (pi-ai), npm does not. Without it Gemini's signatures are not sent back, so do not point `DSH_CMD` at an npm install. Tried with 0.3.0-rc.5 on 2026-12-23; with the patch, everything the orchestrator uses worked.
- A worker model may take a message in a tool result for injected text and refuse it, quite rightly. The prompt therefore tells
  it a code that is new for each attempt (`TIP_CODE`), and only a message with that code is from the user. The user's messages
  outrank the task; a planner's automatic tip (`"by": "planner"` in `TIPS.json`) does not. A message that is not followed is
  reported with "BESKED <nummer> IKKE FULGT:", which gives a push and a red line under 📝 Tip.
- A cloud call can go silent for ever in the middle of an answer, and neither dsh nor the proxy gave up. After `ORCH_STALL_S`
  (300 s, 0 = never) the proxy asks again; the second time in a row the task moves to another model. Never for local models:
  they are silent for minutes while they write a whole file.
- The test review gives the worker findings at most twice (`REVIEW_ROUNDS`): the second time only those that are still there
  ("again"). New ones wait for the milestone review.
- The worker may stop waiting for a test it ordered (`job_kill`), and the bridge used to run it to the end with the next order
  behind it (7 min once). `koer_test.py` now gives a sign of life (`alive-<id>.txt`); a test nobody waits for is stopped when a new
  one is ordered, or answers the new order if the files are the same (`TestBridge._dropped`). Without a new order it runs on:
  the worker may still fetch it with `--vent`.
- A test run by the worker that passed is reused by the final check when nothing changed, and the worker did not
  change files while it ran (`worker_acts`; files the test itself writes do not count). `ORCH_TEST_REUSE=0` turns it off.

## The user

Writes Danish; answer in Danish. Calls the orchestrator "slavepiskeren". Wants proactive improvement ideas.
