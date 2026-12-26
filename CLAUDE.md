# Orchestrator — notes for a new session

A Python script that plans a project in milestones and tasks, hands each task to a coding worker, runs the task's test,
reviews the result and commits it. A web page shows it all live, also on the phone.
Personal paths and setup are in `CLAUDE.local.md` (not in git).

## Read when you need it

- `docs/dev-files.md`: what each file does, and the settings. Read it before changing a file you do not know.
- `docs/dev-lessons.md`: bugs we hit, and why the code is as it is. Read it before changing the worker, the cloud calls,
  the test bridge or the reviews.
- `docs/releasing.md`: how to make a release, step by step. Follow it when the user asks for one.
- `BRUG.md`: how the program is used, and the most used `ORCH_*` variables.

## The parts

- **Run loop**: `orchestrator.py` (`python orchestrator.py run <project>`). **Web page**: `webview.py`, one HTML/CSS/JS string + HTTP API.
- **Planner**: DeepSeek API (default), NVIDIA NIM, Google Gemini, OpenCode Go, Claude Code or a local Ollama model.
- **Worker**: `dsh` (DeepSeek Harness) with a local model (Ollama or Strata) or a cloud model through `liveproxy.py`;
  else Hermes or Claude Code. A task that keeps failing can be escalated to Claude Code.
- **Reviews**: DeepSeek reviews tests, failed tests and whole milestones; the test review can use another model.
- **State**: `<project>\.orch\` (`plan.json`, `settings.json`, `logs\`, `RUN.json`, `STOPPED.json`, `QUESTION.json`).
  A saved setting is picked up between tasks: the run restarts itself.

## How to work on it

- **Restart the web page** after changing `webview.py`: `python orchestrator.py web --restart`. This does **not** stop a running
  project or model test. Never kill the page with everything under it (`taskkill /T`, or stopping the background task it runs in): the
  projects started from it end too. After `web --stop` the page stays down until someone starts it.
- A change to `orchestrator.py` reaches a running project at its next task (it reloads when the code changes).
- `python check.py` runs syntax, page JavaScript and all tests (~45 s); it is also the pre-commit hook.
- Verify page changes in the browser (desktop and phone width). The PC layout (columns) must stay as it is.
- POST requests to the web API need the header `X-Orch: 1`.
- Commit and push each finished change. `docs_sync.py` then updates the READMEs and the wiki by itself.
- Add user-visible changes to `CHANGELOG.md` under "Unreleased".
- Never print or write API key values (`DEEPSEEK_API_KEY`, `NVIDIA_API_KEY`, `GEMINI_API_KEY`, `OPENCODE_GO_API_KEY`, `ANTHROPIC_API_KEY`).
  Read them from user environment variables only.
- Stop only processes you started, by pid.

## Traps

- `settings.json` must be written without a BOM, or it is silently ignored.
- Test commands in a plan must be real PowerShell commands, chained with `; if ($LASTEXITCODE -ne 0) { exit 1 }`.
- Use `run_capped()`, not `subprocess.run(timeout=…)`, for commands that may start other programs.
- `read_plan()` in `webview.py` is cached and shared: do not change what it returns.
- Do not point `DSH_CMD` at dsh from npm: it lacks the desktop app's patch, and Gemini stops working.
- Never let a tool that writes through `craft_proxy.py`: MCP servers run outside the worker's sandbox.
- After patching a file by script, check that no function is defined twice (the last copy wins).
- `py_compile` can fail with "Access is denied" while the web page runs; check syntax with `ast.parse` instead.
- `*.bak*` files are old copies (git-ignored). Ignore them.

## Keep this file short

It is loaded into every session. Only rules that always apply belong here. A new file goes in `docs/dev-files.md`,
the story behind a bug in `docs/dev-lessons.md`.

## The user

Writes Danish; answer in Danish. Calls the orchestrator "slavepiskeren". Wants proactive improvement ideas.
