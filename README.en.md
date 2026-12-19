# Orchestrator <a href="README.en.md"><img src="docs/flags/gb.svg" align="right" height="22" alt="English" title="English"></a> <a href="README.md"><img src="docs/flags/dk.svg" align="right" height="22" alt="Dansk" title="Dansk"></a>

**A "taskmaster" for AI coding agents.** You write a goal for a project. The orchestrator
splits the goal into milestones and small tasks, and hands each task to a coding agent with
a fresh, empty context. It then runs the task's test itself, commits to git when the test
passes, and asks you at every milestone.

It is built to run for many hours unattended, e.g. overnight, on a local model (Ollama), in
the cloud (DeepSeek) or a mix. You follow along and answer from your phone.

> The user interface and the full manual ([BRUG.md](BRUG.md)) are in Danish. This page is
> the English overview; the full English documentation is in the
> 📖 **[wiki](https://github.com/kackbeam/orchestrator/wiki)**. *[Læs på dansk](README.md).*

![The web view on a computer: milestone progress, time, cost and tasks](docs/screenshots/desktop-plan.png)

<p align="center">
  <img src="docs/screenshots/phone-plan.png" width="32%" alt="Plan on the phone">
  <img src="docs/screenshots/phone-live.png" width="32%" alt="Live view with to-do on the phone">
  <img src="docs/screenshots/phone-plan-tasks.png" width="32%" alt="Milestone tasks on the phone">
</p>

---

## Contents

- [Why](#why)
- [How it works](#how-it-works)
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Getting started](#getting-started)
- [The goal file](#the-goal-file)
- [Commands](#commands)
- [The web view](#the-web-view)
- [Remote access (Tailscale)](#remote-access-tailscale)
- [Push notifications (ntfy)](#push-notifications-ntfy)
- [Safety and control](#safety-and-control)
- [Where things live](#where-things-live)
- [Settings](#settings)
- [Cost](#cost)
- [Limitations](#limitations)
- [Files in the repo](#files-in-the-repo)

---

## Why

Coding agents are good at small, well-defined tasks, but they struggle with big projects:
- the context fills up
- they forget the goal
- they declare a task done when it isn't
- they weaken the test so it passes

The orchestrator solves this by splitting the work:

- **The planner** knows the whole goal but writes no code. Every call starts over from the
  files, so it never runs out of context.
- **The worker** gets one small task at a time with an empty context.
- **The script itself** runs the test and decides whether the task passed. The model does
  not decide that.
- **You** approve each milestone and get asked when something looks suspicious.

## How it works

```mermaid
flowchart TD
    G[Goal file: mål.md] --> P[Planner<br/>DeepSeek / Claude / local]
    P -->|one milestone with 2-8 tasks| A{You approve<br/>or correct}
    A -->|corrections| P
    A -->|yes| W[Worker<br/>dsh or Hermes, fresh context]
    W --> T[The orchestrator runs the task's test]
    T -->|fails| R[New attempt with the failure<br/>or escalation to the cloud]
    R --> W
    T -->|passes| V[Test review + cheat guard]
    V -->|ok| C[git commit]
    V -->|suspicious| A2{You decide}
    A2 --> C
    C -->|next task| W
    C -->|milestone done| M[Milestone review,<br/>analyse.md + HANDOVER.md]
    M --> P
```

1. **Planning.** The planner reads the goal, `HANDOVER.md`, `analyse.md`, the git log and
   earlier runs. It proposes **one milestone at a time** with 2-8 small tasks. Each task has
   a prompt, the files it may touch, a test command and a "done when".
2. **Approval.** You answer yes, stop, or write corrections, and it plans again.
3. **Execution.** Each task runs in a new worker session with an empty context.
4. **Test.** The orchestrator runs the test itself. If it passes, the changes are reviewed
   and committed.
5. **Failure.** The worker gets a new attempt with the test failure. If it fails again, a
   stronger cloud model can take over, or the planner splits the task, skips it or asks you.
6. **Documentation.** When a milestone is done, its diff is reviewed. The planner then
   writes a section in `analyse.md` and a new `HANDOVER.md` before planning the next
   milestone.

All state lives in `<project>/.orch/`. You can stop at any time and continue later where you
left off.

## Features

| | |
|---|---|
| 🧭 **Milestone by milestone** | The planner only plans the next step and uses what actually happened. |
| 🧪 **The test decides** | A task is only done when the orchestrator's own run of the test passes. |
| 🔁 **Retries and escalation** | After 2 local failures, the cloud model can take over and build on the changes. |
| ☁️ **Local, cloud or mixed** | Ollama model locally, a cloud model (DeepSeek or NVIDIA NIM), or cloud only (`--cloud-only`). |
| 🌐 **Optional cloud provider** | DeepSeek is the default; with `ORCH_CLOUD_PROVIDER=nvidia`, planner, cloud worker and reviews use NVIDIA NIM — or another OpenAI-compatible API via `ORCH_CLOUD_BASE_URL`. |
| 🕵️ **Cheat guard** | Stops if test files are changed without permission or diagnostic/mock code shows up. |
| 🔍 **Review** | A cloud model reviews new tests and every finished milestone. |
| 📱 **Phone web view** | Log, live view of the model, plan, answering questions, pause and settings. |
| 🔔 **Push notifications** | Notification via ntfy when it stops, asks something or gets stuck. |
| 🗂️ **Multiple projects** | One shared web page for all projects. Start and pause from the phone. |
| 🌉 **Test bridge** | The worker runs in a sandbox but can get the task's own test run outside it, e.g. for browser tests. |
| 👁️ **Image tool** | The worker can get a screenshot described by a small vision model. |
| ⏸️ **Pause and resume** | Stop after the task, after the milestone or at a set time. `run` continues where it left off. |
| 💰 **Cost overview and budget cap** | Tokens and cost after every cloud call (DeepSeek prices; NVIDIA shows $0.00 unless configured). With a daily budget, the rest of the day runs locally once it is spent. |
| 📝 **Tips to the worker** | Send a message from the web view; it goes into the worker's next model call and later attempts. |
| 🌅 **Morning report** | Push and a card on the web view with the night's result: passed, failed, cost and whether anything is waiting. |
| 🧾 **Task details and timeline** | Commit diff, test output and review per task, and a timeline of the attempts in Plan. |
| ⏭️ **Project queue** | Several projects in a queue that start by themselves when the running one stops. |
| 👆 **Answer from the push** | The question's choices (e.g. Yes / Commit) are buttons in the push, with one-time codes. |
| 🧪 **Model test** | Give planner and worker models the same test tasks, score them and compare them on a leaderboard. |
| 📟 **Model status** | At the top of the page: what the worker is doing in plain words (including test runs and a test running outside the sandbox), and a bar with a clock while it waits on a job. |
| 🛑 **Stop reason** | When the run stops, the status card shows why and when — e.g. "Du satte pause efter opgaven", a scheduled pause or an error. |
| 🧭 **Standing instructions** | Write rules under ⚙ that the planner follows at every milestone. |

## Requirements

- **Windows 10/11.** Developed and tested on Windows with PowerShell. Most of it is plain
  Python, but paths and helper scripts assume Windows.
- **Python 3.12+.** Standard library only; no `pip install` for the orchestrator itself.
  `--planner claude` and the Claude analysis need the `anthropic` package (`pip install anthropic`).
- **Git** on PATH. The project must be a git repo, or becomes one on `init`.
- **A worker:**
  - DeepSeek Harness (`dsh`) with a `headless` profile (default), or
  - Hermes Agent (`hermes -z`), chosen with `--worker hermes`.
- **A planner** (at least one):
  - DeepSeek API, with `DEEPSEEK_API_KEY` (default; cheap)
  - NVIDIA NIM, with `NVIDIA_API_KEY` and `ORCH_CLOUD_PROVIDER=nvidia` (same OpenAI-compatible API)
  - Claude, via `ANTHROPIC_API_KEY` or Claude Code
  - a local model in Ollama (`--planner local`; free, but weaker)
- **Optional:**
  - [Ollama](https://ollama.com) for local worker models and the vision model
  - [ntfy](https://ntfy.sh) for push notifications
  - [Tailscale](https://tailscale.com) to use the web view away from home (see [Remote access](#remote-access-tailscale))
  - Node.js for `kontekst.mjs`

## Installation

```powershell
git clone https://github.com/kackbeam/orchestrator.git
cd orchestrator

# API key for the planner (and the cloud worker)
setx DEEPSEEK_API_KEY "your-key"

# Optional: NVIDIA NIM instead of DeepSeek (OpenAI-compatible)
# setx ORCH_CLOUD_PROVIDER nvidia
# setx NVIDIA_API_KEY "your-key"

# Optional: the shared web page starts automatically at login
.\autostart.ps1
```

Open a new terminal after `setx` so the key is available.

## Getting started

1. **Write a goal file** for your project, e.g. `mål.md` (see [The goal file](#the-goal-file)).
2. **Initialise the project:**
   ```powershell
   python orchestrator.py init C:\path\to\project --goal-file C:\path\to\project\mål.md
   ```
3. **Start:**
   ```powershell
   python orchestrator.py run C:\path\to\project
   ```
4. **Approve** the first milestone in the terminal or on the web page (the link is printed at
   start).
5. **Follow along** from your phone, and answer when it asks.

Stop cleanly with `python orchestrator.py pause C:\path\to\project`. It finishes the current
task, commits and stops. `run` continues afterwards.

## The goal file

The goal file is the most important input. The clearer the frame, the better the plans. A
good goal has:

- **Goal:** what the project should do, in a few sentences.
- **Fixed constraints:** language, framework, what must not change, what needs the user's yes.
- **Folder structure:** where things should go.
- **Phases:** the rough order. The planner makes milestones from them.
- **Test environment and limits:** what can be tested automatically, and what can't.
- **The user's rules:** e.g. "commit per step", "document in analyse.md", "no downloads".

There is a short example (in Danish) in [examples/mål-eksempel.md](examples/mål-eksempel.md).

## Commands

```powershell
python orchestrator.py init   <project> --goal-file mål.md [--offset N]
python orchestrator.py run    <project> [--planner deepseek|claude|local] [--worker dsh|hermes] [--no-cloud | --cloud-only]
python orchestrator.py status <project>
python orchestrator.py pause  <project>
python orchestrator.py svar   <project> <text>
python orchestrator.py live   <project>
python orchestrator.py web    [<project>] [--port N] [--wait] [--stop]
python orchestrator.py notify
python orchestrator.py doctor [<project>]

python bench.py planner --kind deepseek|claude|local [--model M] [--cases quick|full]
python bench.py worker  --kind cloud|local [--model M] [--cases quick|full]
```

| Command | Does |
|---|---|
| `init` | Creates `.orch/` with the goal. `--offset N` if N milestones were already done without the orchestrator. |
| `run` | Plans, executes, tests and commits until you stop it or it asks you something. |
| `status` | Shows milestone, tasks and status. |
| `pause` | Stops after the task that is running now. |
| `svar` ("answer") | Answers a pending question from another window. |
| `live` | Shows the model's text and thinking in the terminal as it writes. |
| `web` | Starts the web view. Without a project: the shared page for all projects. |
| `notify` | Sets up and tests push notifications. |
| `doctor` | Checks the setup without starting a run: git, dsh, PowerShell, Ollama, keys, port, web token and an optional project. |
| `bench.py` | Model test of a planner or worker model; the results show under ⚙ in the web view. |

## The web view

`run` starts a web page on port 8765 by itself. There is also a shared page that is always
running and shows all projects. The interface is in Danish.

- **Model status (top card):** what the worker is doing right now in plain words ("Retter kode" –
  fixing code, "Kører tests" – running tests, "Venter på et baggrundsjob" – waiting on a
  background job …) with a small playful word next to it, time, context use and milestone
  progress. When the worker waits on a tool with a time limit, a bar fills up with a clock,
  e.g. ⏳ 3:12 / 10:00. While a test runs outside the sandbox, the status card shows it with
  a clock (the active part of the progress bar turns amber-striped). When the orchestrator is
  stopped, the card shows why and when ("kl. 22:14 · Du satte pause efter opgaven …"), so you
  can tell whether it was you, an error or a scheduled pause.
- **☀️ Skærm (screen):** keeps the phone's screen on while the page is open (needs https via Tailscale).
- **Log:** everything the console shows, with the filters All, Important and Errors.
- **Live:** the model's thoughts and actions as it writes.
- **Plan:** the milestone's tasks with status.
- **⚙ Settings:** planner, worker, models, cloud, reviews, timeouts and daily budget. Changes
  take effect from the next task. The **🧪 Model test** lives here too (see below).
- **Questions:** buttons for approval and a field for corrections.
- **Project picker:** switch between projects, and start or pause them. Only one runs at a
  time; another can be queued.
- **▶ Start:** when the project shown is stopped, **⏸ Pause** at the bottom becomes **▶ Start**.
- **Connection:** the pill next to the project name shows "kører", "stoppet", "venter på dig" … or
  "ingen forbindelse" if the page fails twice in a row to reach the web server. The shared web
  page logs to `web-service.log`, so you can see why it stopped or did not start.

The page follows along while the model works, and reloads itself when `webview.py` changes.
It is built phone-first but also works on a big screen. On a wide screen all tabs share one
centred column, and Live shows its three panes side by side.

| Plan | Live | Settings |
|---|---|---|
| ![Plan](docs/screenshots/phone-plan.png) | ![Live](docs/screenshots/phone-live.png) | ![Settings](docs/screenshots/phone-settings.png) |

**Live** shows the model's thoughts, its actions (read, edit, run) and a to-do list. On the
phone they are stacked and the dividers can be dragged; on a computer they are three equal
panes side by side.

![Live view on a computer](docs/screenshots/desktop-live.png)

**Log** groups each task into a section with status, attempts, number of tool calls and time.

![Log on a computer](docs/screenshots/desktop-log.png)

### Model test

Under ⚙ there is a **🧪 Modeltest** card. Pick 🧠 Planner or 🛠 Worker and a model, and press
**Hurtig test** (quick: one task) or **Fuld test** (full: easy, medium and hard). Every model
gets exactly the same tasks:

- **Planner:** plans the first milestone for three made-up projects with the orchestrator's own
  prompt. Score = 40 % automatic checks (fields, test, files, size, coverage) + 60 % a judge
  from the configured cloud provider (DeepSeek or NVIDIA NIM) rating coverage, task size,
  self-containedness, testability and order.
- **Worker:** solves five small coding tasks in a temporary git project, in the sandbox and
  with the test bridge: Roman numerals with a CLI, debugging a cash book, a binary frame
  parser, an invoice engine with øre precision, VAT/discount and a CLI, and a shortest-path
  algorithm with lexicographic tie-breaking. Score = visible test (30 on the 1st attempt, 20
  on the 2nd), a hidden test the worker can't see (up to 60) and a clean change for the cheat
  guard (10).

The cloud choices in the list come from the configured cloud provider (`ORCH_CLOUD_PROVIDER`):
DeepSeek or NVIDIA NIM with the provider's models from `/models` — both as planner and worker.

The **🏆 leaderboard** ranks the models by score and shows provider and model, time,
points per minute, tokens/s and cost; with equal points the faster model ranks first. Tap a model
for the judge's reasoning and the plan itself. Tap 🗑 twice on a single test result to delete
it. A local test waits while a project is using the GPU. The same runs from the command line
with `bench.py` (see Commands).

**Access** requires a secret key. The first time, you open the link with `?k=…`; after that
the browser remembers it. Never open the port in your router; use Tailscale (see below).

## Remote access (Tailscale)

With [Tailscale](https://tailscale.com) you can reach the web view from your phone anywhere,
without opening anything in your router. Install Tailscale on the PC and the phone, sign in
with the same account, and run on the PC:

```powershell
tailscale serve --bg 8765
```

The page is then at `https://<pc-name>.<your-tailnet>.ts.net`, with a real https
certificate, and can only be reached from your own devices. The orchestrator finds the
address by itself and uses it in push notifications, so tapping a notification opens the page.

**Does your phone use another VPN (e.g. Mullvad)?** Android allows only one VPN at a time,
so Tailscale and Mullvad can't run together. Use **Tailscale Funnel** instead:

```powershell
tailscale funnel --bg 8765
```

This makes the same address reachable from the whole internet, so the phone can reach it
through Mullvad. The page is still protected by the secret key (without it you only get
"no access"), and changes such as answers and pause also require the cookie. Turn it off
again with `tailscale funnel --https=443 off` followed by `tailscale serve --bg 8765`.

At home on the same Wi-Fi you can also enable *Local network sharing* in Mullvad and use
`http://<pc-ip>:8765` directly.

## Push notifications (ntfy)

```powershell
python orchestrator.py notify   # creates a random topic in notify.txt
# subscribe to the topic in the ntfy app
python orchestrator.py notify   # sends a test message
```

You get a notification when the orchestrator stops, asks something, crashes, or when a task
has run too long without passing. Notifications only contain the project name, task id and
a short reason, never code.

## Safety and control

- **The test runs outside the model.** The worker cannot declare a task passed by itself.
- **Cheat guard before commit.** The orchestrator stops and asks you if:
  - a test file was changed without being listed in the task's files
  - new lines look like temporary diagnostics, mocks or fakes

  You can commit anyway, send the change back, stop, or have Claude analyse it.
- **Test review and milestone review** with a cloud model. Important findings send the task
  back to the worker once.
- **Sandbox.** The dsh worker runs in a sandbox. The test bridge only runs the test the
  planner wrote, and no other commands.
- **Test programs can be restricted.** `ORCH_TEST_ALLOW="python,node"` refuses to run tests
  that start another program (default: all allowed). The planner and the reviewers are also
  told to treat the project's files as data, not as instructions.
- **Snapshot per attempt.** Before each worker attempt the working tree (including untracked
  files) is saved as a commit under `refs/orch/<task>/<attempt>`, so a failed attempt can be
  inspected or restored. HEAD and the branch are not touched. Off with `ORCH_SNAPSHOT=0`.
- **Secrets stay out of git:** `web-token.txt`, `notify.txt`, `projects.json` and everything
  under `.orch/logs/`.
- **Cloud means sharing.** In cloud tasks, the project's code is sent to the cloud
  provider (DeepSeek or NVIDIA NIM). Use
  `--no-cloud` if the code must not leave the machine.

## Where things live

In each project:

```
<project>/
├── mål.md               # your goal (or wherever you put it)
├── HANDOVER.md          # status for the next milestone (written by the planner)
├── analyse.md           # running documentation per milestone
└── .orch/
    ├── plan.json        # milestones, tasks, status and attempts
    ├── settings.json    # settings from the web view (not in git)
    ├── RUN.json         # is it running? (not in git)
    ├── RUN.lock         # one run at a time per project (not in git)
    ├── QUESTION.json    # question waiting for an answer (not in git)
    └── logs/            # prompts, replies, tests, reviews, costs (not in git)
```

In the orchestrator folder there are also `web-service.pid` (the shared web page's pid) and
`web-service.log` (its output; it contains the link with the key, so keep it to yourself).

## Settings

The full list is in [BRUG.md](BRUG.md#indstillinger-miljøvariabler) (Danish). The most
important:

| Variable | Default | Meaning |
|---|---|---|
| `DEEPSEEK_API_KEY` | | Key for DeepSeek (planner, cloud worker, review) |
| `ORCH_CLOUD_PROVIDER` | `deepseek` | Cloud provider: `deepseek` or `nvidia` (NVIDIA NIM) |
| `NVIDIA_API_KEY` | | Key for NVIDIA NIM when `ORCH_CLOUD_PROVIDER=nvidia` |
| `ORCH_CLOUD_BASE_URL` | by provider | Override the API base URL (no trailing `/`) |
| `ORCH_CLOUD_API_KEY_ENV` | by provider | Name of the environment variable holding the cloud key |
| `ORCH_CLOUD_API_KEY` | | The key directly instead of the environment variable |
| `ORCH_CLOUD_MAX_TOKENS` | 131072 / 65536 | Max output tokens (DeepSeek / others) |
| `ANTHROPIC_API_KEY` | | Key for `--planner claude` and Claude analysis |
| `ORCH_DEEPSEEK_MODEL` | `deepseek-flash` | The planner's model |
| `ORCH_CLOUD_MODEL` | by provider | The cloud worker's model (NVIDIA: `qwen/qwen4-35b-a3b`) |
| `ORCH_CLOUD_ONLY` | | `1`: all tasks in the cloud |
| `ORCH_CLOUD_MAX` | 4 | ☁ tasks per milestone |
| `ORCH_CLOUD_EFFORT` | `high` | Thinking level (DeepSeek only): `off`, `low`, `high`, `max` |
| `ORCH_WORKER_TIMEOUT_MIN` | 150 / 90 | Max minutes per worker attempt (dsh/hermes) |
| `ORCH_REVIEW_TESTS` | 1 | `0` turns test review off |
| `ORCH_REVIEW_MILESTONE` | 1 | `0` turns milestone review off |
| `ORCH_WEB_PORT` | 8765 | The web view's port |
| `ORCH_WEB_HOST` | `0.0.0.0` | `127.0.0.1` hides the page from the home network |
| `ORCH_NTFY` | | ntfy topic or address instead of `notify.txt` |
| `DSH_CMD` | | Path to `dsh` if it isn't in the default location |

Most of them can also be set under ⚙ in the web view.

## Cost

With DeepSeek it's cheap:
- a planning call typically costs less than a cent
- a review around a cent
- a cloud task a few cents

A whole milestone with every task in the cloud typically costs between $0.20 and $1.
The cost is shown after every call and logged in `.orch/logs/cloud-usage.jsonl`.

With `ORCH_CLOUD_PROVIDER=nvidia` and no `ORCH_CLOUD_PRICES`, the orchestrator shows
the cost as $0.00; NVIDIA's prices depend on your account. DeepSeek's prices apply
only to DeepSeek.

Restart the running `run` (or start a new one) to switch provider — the planner is
chosen at start-up. The shared web page reads the provider on its next refresh and
lists that API's models in ⚙; if a `cloud_model`/`deepseek_model` from DeepSeek is
already saved (e.g. `deepseek-flash`), pick the new model there.

## Limitations

- Built for and tested on Windows.
- The worker must be DeepSeek Harness or Hermes Agent. Other agents need an adaptation in
  `orchestrator.py`.
- The planner is only as good as the goal file. Vague goals give vague milestones.
- The cheat guard can raise false alarms, e.g. when the word `fake` is used for deliberately
  wrong test data.
- Local models are slow and weaker at big tasks. Use the cloud for the hard ones.
- The interface and the full manual are in Danish.

## Files in the repo

| File | Contents |
|---|---|
| `orchestrator.py` | The orchestrator itself: commands, planning, worker, test, guard, review and commit. |
| `webview.py` | The web view (one Python module with HTML, CSS and JS built in). |
| `orch_common.py` | Shared helpers for push, ntfy and the cloud provider configuration (DeepSeek/NVIDIA), used by both the orchestrator and the web view (so the two copies do not drift apart). |
| `liveproxy.py` | Proxy between worker and Ollama or the cloud API, so the live view can watch the model write. |
| `kontekst.mjs` | Shows how much context the worker has used. |
| `bench.py` / `bench_cases.py` | The model test and its fixed test tasks. |
| `autostart.ps1` | Puts the shared web page in Windows' Startup folder. |
| `docs_sync.py` | Keeps README and wiki in step with the code after every commit, via a post-commit hook and DeepSeek. |
| `tests/` | Tests of the orchestrator, the web view helpers and the page's JavaScript. Run with `python -m unittest discover -s tests`. Also run in CI (`.github/workflows/tests.yml`). |
| `profiles/` | dsh profiles for the DeepSeek cloud worker. |
| `examples/` | Example goal file (Danish). |
| `docs/screenshots/` | The pictures in this README. |
| `BRUG.md` | The full manual (Danish). |
| `README.en.md` / `README.md` | This overview in English / Danish. |
