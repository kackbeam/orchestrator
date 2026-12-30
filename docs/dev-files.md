# Files and settings

What each file does. The rules for working on the project are in `CLAUDE.md`.

## Files

| File | What |
|---|---|
| `orchestrator.py` | The run loop: planner classes, `run_worker`, test bridge, reviews, questions, cloud fallback, Claude worker. `python orchestrator.py run <project>`; subcommands `web`, `pause`, `svar`, `status`, `live`, `notify`. |
| `webview.py` | The web page (one HTML/CSS/JS string + HTTP API). Tabs Log, Live, To-do (phone), Plan, Orchestrator, 🎓 Worker-regler (`renderRules()`: learned, own and fixed rules), Dokumentation (computer), 👾 Crew, ⚙. A phone gets its own dashboard (class `ph` on `<html>`, chosen in the head; CSS under 📱, `phStart()` at the end of the script): the same elements moved into Hjem/Mere, so a new header or footer element must be given a place there too. Every other screen gets the computer's in the same way (class `dk`, CSS and `dkStart()` under 🖥). What the two share is `homeDraw()` and `MORE`. The hidden `<nav>` holds the click that opens each tab; both menus use it. The computer's windows are dragged with `.dkz` bars (`dkBars()`); the sizes are in `localStorage.orchPcSize`, and a window on Hjem needs an `id` to get a height of its own. A new header or footer element must be tried in both dashboards. `read_plan()` is cached and shared: do not change what it returns. |
| `milestone_restart.py` | "↺ Start forfra" and "⏪ Rul tilbage hertil": runs a milestone again or has it planned anew, with the files rolled back; later milestones leave the plan. |
| `milestone_test.py` | "🧪 Milepælens test" on the Plan tab: runs the milestone's last passed test, or all of them, in a process of its own (`orchestrator.py gate`). State in `.orch\logs\milestone-tests.json`. `wait()` holds a run back meanwhile. |
| `project_add.py` | "➕ Tilføj projekt" in the project list: `check()` says what a folder is and refuses the ones that cannot be a project, `init()` gives it a plan (and git) or leaves it as it was, `clone()` downloads one of the user's own repositories with `gh` in a thread; `job()` tells how it goes (in memory, so gone after a restart of the page). |
| `project_delete.py` | "🗑 Slet" in the project list: off the list, or the folder to the Recycle Bin. `why_not()` lists folders that are never deleted. "📦 Arkivér" is only the mark `archived` in `projects.json` (`archive_project()` in `webview.py`); `projects()` leaves those out unless called with `archived=True`. |
| `finish_check.py` | "🏁 færdigt" and the Færdig-tjek. `mark()` keeps the planner's reason in `.orch\FINISHED.json`; it counts until the goal, the milestones, a waiting wish or a note changes (`plan_sig()`). `/api/start` answers 409 for a finished project unless `again` is sent. The check (`orchestrator.py tip --finish-check`, state in `FINISH_CHECK.json`) collects facts, runs the newest milestone's test through `milestone_test.py` and asks `finish_judge()`; `verdict()` never lets the model overrule a failed test or an open task. |
| `outside_work.py` | "🔍 Review og vis" in the project list: finds commits and files changed outside the orchestrator since the last run (logs + git reflog) and holds the prompt for the review of the plan. `/api/start` answers 409 until `PROJECT_REVIEW.json` is done for those changes. `python orchestrator.py run` in a terminal is not blocked. |
| `infopanel.py` | The panels »Lige nu« and »Det store billede« on the computer page: facts from the project's files, plus a text the planner writes only when something has happened (`due()`). Saved in `.orch\INFO.json`. |
| `image_looks.py` | 👁 lines in the log: keeps a copy of each picture the vision model described, with question and answer, in `.orch/logs/vision` (newest 200). The log line ends with its id (`#1a2b3c4d`, hidden on the page); `/api/look` and `/api/look/image` read it. A line without an id shows the project's file as it is now. |
| `docfiles.py` | Files behind the Dokumentation tab: documentation, and a source file tapped in the log (`read_source`, which refuses keys, hidden files and what git ignores). |
| `reverse.py` | "🔬 Reverse engineering": unpacks a program, picks ILSpy/jadx/Ghidra and sets up the project. |
| `amiga.py` | Amiga for `reverse.py`: reads files from `.adf` disks and rewrites 68000 programs (hunk files) as ELF for Ghidra, with names on the hardware registers. `prepareAmiga()` in `Query.java` does the Ghidra part. |
| `report_review.py` | Review af rapporter i reverse engineering-projekter: rapporten og de metoder, den nævner, sendes til test-review-modellen (`review_reports`). Finder metoderne med `members()` i `reverse_template/tests/check_report.py`. |
| `craft_proxy.py` | Craft Anything til workeren (`craft_anything`): MCP-filter, der kun lader læseværktøjerne i `ALLOWED` igennem, og kun for filer i projektmappen. MCP-servere kører uden for workerens sandkasse, så tilføj aldrig et værktøj, der skriver. |
| `worker_score.py` | Karakter (1-10) og kort review af worker-modellen efter hver milepæl; gemmes i milepælens `worker_score`. |
| `worker_lessons.py` | Lærte regler pr. worker-model: forslag ud fra det, test-reviewene sender opgaver tilbage for (må skærpe en fast regel), ellers ud fra gentagne svagheder i `worker_score`; en regel kan gælde kun opgaver om reverse engineering (`"only": "reverse"`); godkendes på siden Worker-regler, gemmes i `worker-lessons.json` (ikke i git) og gælder i alle projekter. `measure()` spørger efter hver milepæl en dommer, hvilke nye fejl reglerne er imod (`hits`, `checked` på reglen); `effect()` gør det til farven på siden. `ALIAS` samler én model, der hedder noget forskelligt hos to udbydere; `own` på en regel holder den andens ældre opgaver ude af målingen. |
| `orch_common.py` | Shared config: `CLOUD_MODELS`, `CLOUD_PRESETS`, `cloud_config()`. |
| `run_lock.py` | One run at a time: the run holds an operating system lock on `run.lock` (git-ignored) while its process lives. `holder()` tells who has it, also when `RUN.json` is lost. Tests must patch `run_lock.FILE`. |
| `strata_server.py` | Strata (faster local server than Ollama) as worker: `start()`/`release()` make the two take turns on the graphics card, `ask()` answers local reviews while the worker is on Strata. Models in `MODELS`, chosen as `dsh_model` = `strata-…`; never downloads anything. Tests run with `ORCH_STRATA_PORT=1`, so they cannot touch a real server. |
| `liveproxy.py` | Proxy between dsh and Ollama/cloud; live text, token counts, tool-name rewriting (`shell`/`bash` → `pwsh`). It also knows dsh's subagents by their first message: their model calls are marked 🧩 in the live file, `on_agent` tells the log what they do, and calls that overlap are written one after the other. The worker's own subagents have a switch (`subagents` in `settings.json`, `ORCH_SUBAGENTS`): `cloud` sends a local worker's subagents to the cloud model (`Route`, `helper_route()`); off, `tools_off_patch()` in `orchestrator.py` takes their tools out of dsh and the rule out of the prompt. |
| `crew.py` | 👾 Crew, only for fun: which character plays which subagent (`CREW` in `orchestrator.py`; the log line gets it as `agent-1/J-Rod`), the numbers in `crew.json` (git-ignored, all projects), levels, badges and profile texts. `NAMES` must match `CREW` in `webview.py`. Nothing is saved in tests and model tests. |
| `scout.py` | Spejderen før en stor opgave, slået fra som standard (`scout` i `settings.json`, kontakten på fanen Crew; `ORCH_SCOUT=1` slår den til, `ORCH_SCOUT_MIN_KB`; aldrig når workeren kører på en lokal model; efter en vis tid skal den svare): et eget dsh-forløb, som liveproxy låser til at læse og søge. Oversigten gemmes som `.orch/logs/scout-<opgave>-<base>.md` og genbruges ved næste forsøg. |
| `worker_check.py` | 📝 Tip while a task runs: the prompt, the answer's form (`verdict`: `on_track`, `stuck`, `looping`, `off_course`) and the worker's newest steps from `events.jsonl`. `cmd_tip()` in `orchestrator.py` uses it when the page asks and a task runs; `on_track` and `stuck` never send a message. `same_failure()` counts how many runs in a row the same part of the test has failed (numbers are ignored, headings and passed checks are left out); from `STUCK_AFTER` (3) `on_track` becomes `stuck`, whatever the planner says. |
| `find_cause.py` | 🔎 Find årsagen under 📝 Tip: the prompt, the answer's form and the steps Claude shows. `find_cause_post()` in `webview.py` starts, stops and sends; `cmd_find_cause()` in `orchestrator.py` asks Claude Code in the project folder with `READ_ONLY` (`--restricted`, only Read, Glob and Grep, not `SECRET_FILES`). State in `.orch\CAUSE.json`; a message the user asked for is sent only when the user presses. `auto_find_cause()` in `orchestrator.py` starts it by itself after three equal failures (`auto_cause` in `settings.json`, `ORCH_AUTO_CAUSE`), called where a test run has failed; a sure answer is then sent with `"by": "claude"` in `TIPS.json`, an unsure one gives a push. |
| `attempt_notes.py` | Overlevering til næste forsøg: rettede og læste filer, sidste kommandoer og workerens sidste ord fra det forrige forsøgs `events.jsonl` plus `git status`, uden et modelkald. |
| `bench.py`, `bench_cases.py`, `bench_cases_v2.py` | Model test (planner P1–P3, worker W1–W3, v2: W4–W6; `bench_cases.pick()` says which a test runs), results in `bench\results.jsonl`, queue in `bench\queue.json`. |
| `speed_test.py` | Tokens-per-second test; results in `bench\speed_results.jsonl`. |
| `watch.py` | Watcher during a model test (warns on silence / error lines, push to phone). |
| `check.py` | Syntax, page JavaScript and all tests in parallel (~45 s). `--install` makes it the pre-commit hook. |
| `docs_sync.py` | Post-commit and post-merge hooks in the main folder (nothing in a worktree): writes README/README.da/wiki updates and pushes "Docs:" commits by itself. |
| `docs/milestone-check.md` | Agreement with PeekaBug for "🔍 Tjek milepæle" (check finished milestones against today's code): commands, files, locks. Dropped by the user 2026-12-25 and never built; kept for the reason why. |
| `CHANGELOG.md` | "What's new in x.y" per release. Releases are git tags: `Version_1.8` etc. |
| `docs/releasing.md` | How to make a release, step by step. |
| `tests\` | `python -m unittest discover tests` |

`*.bak*` files are old copies (git-ignored). Ignore them.

## Planner, worker and reviews

- Claude Code as planner is `claude -p`, on the subscription.
- After N failed attempts a task can be escalated to Claude Code as worker (`claude_escalate`), or Claude Code does every task
  (`worker` = `claude`, model in `claude_worker_model`: `opus` or `haiku`). Then `CLOUD` is off and DeepSeek only reviews.
- The test review runs in the test bridge while the worker is at it, and can use Claude, NVIDIA, Gemini, OpenCode Go or a local model instead
  of DeepSeek (`test_reviewer`).

## Settings

`<project>\.orch\settings.json`, edited from ⚙ or the header (click Planner / Worker).
Keys: `planner`, `claude_model`, `nvidia_planner_model`, `gemini_planner_model`, `opencode_planner_model`, `planner_effort`, `worker_effort` (levels per model: `_THINK` in `orch_common.py`), `deepseek_model`, `worker`, `cloud` (`auto`/`off`/`only`),
`cloud_provider`, `cloud_model`, `dsh_model`, `cloud_max`, `claude_escalate`, `claude_worker_model`, `review_*`, `milestone_reviewer`, `fail_reviewer`, `guard_judge`, `finish_judge`, `worker_score` (each `provider:model`; `ROLE_ENV` in `orchestrator.py`, `revItems` in `webview.py`), `test_reviewer`, `test_review_deepseek_model`, `test_review_claude_model`, `test_review_nvidia_model`, `test_review_gemini_model`, `test_review_opencode_model`, `test_review_local_model`, `worker_timeout_min`, ...
They map to `ORCH_*` environment variables (`SETTINGS_ENV` in `orchestrator.py`).
**A saved change is picked up between tasks**: the run restarts itself (`RELOAD_EXIT`) when the settings hash changes.
