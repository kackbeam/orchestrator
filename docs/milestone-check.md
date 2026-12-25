# Milestone check: agreement between the orchestrator and PeekaBug

Status: **dropped by the user 2026-12-25, never built. Do not suggest it again.** The rest of this page is the agreement as it was approved on
2026-12-24, kept only as a record.

Why: the measurements in "Before it is built" were done with the local model Qwen4. It was exact enough, but the check found too little of use.
- 24 finished tasks from Bailey and CastArkade against today's code: 341 requirements in 101 minutes, and one shown as missing. That one was true
  but of no use (3 decimals instead of 2).
- Six tasks with two requirements removed from the code on purpose: 11 of the 12 were shown as missing.
- Over all 30 tasks 23 were shown as missing: 2 were false alarms and 1 was doubtful.

The full numbers are in PeekaBug's `HANDOVER.md`, "The measurement on old tasks". The sketch of the page was deleted with this note; it is in the
git history (commit 2ef1511, `docs/milestone-check-sketch.html`).

The user presses a button in the orchestrator. PeekaBug then checks whether the finished milestones of a project still meet what
was ordered, in the code as it is today. The orchestrator shows the progress and the result.

The orchestrator already reviews the diff of each milestone when it ends (`review_milestone`). This check is something else: it
looks at old milestones again, against today's code. Version 1 does only that. It does not hunt for other bugs.

## Who does what

| | Orchestrator | PeekaBug |
|---|---|---|
| Writes in | the project's `.orch` | its own `data` folder only |
| Reads | PeekaBug's result file | the order, and the project's code (read only) |
| Decides | when a check may start, and what the user sees | how the code is read, and which model reads it |
| Never does | reads PeekaBug's other files, kills its process | changes a project, its `.orch` or its git |

## Finding PeekaBug
The folder in `ORCH_PEEKABUG`, else a folder `PeekaBug` beside the orchestrator. It counts when `.venv\Scripts\python.exe` and
`peekabug\__main__.py` are there and `check info` answers with a protocol the orchestrator knows. Otherwise the button is not shown.

## Commands
All run without a window, from PeekaBug's folder, as `.venv\Scripts\python.exe -m peekabug check ...`:

| Command | Does |
|---|---|
| `info` | Prints one JSON object and ends within 10 seconds. Loads no model |
| `start --order FILE` | Copies the order, checks it, and works until it is done. The orchestrator starts it detached |
| `stop --id ID` | Asks a running check to stop. It releases the graphics card and ends within 30 seconds, except while the model is loading: that can take minutes |
| `resume --id ID` | Goes on with a stopped or interrupted check. Finished tasks are kept when their files are unchanged |

Exit codes: 0 done or stopped as asked, 1 unexpected error, 2 the order cannot be used, 3 the graphics card is in use. The result
file has the same in `state` and `error`; the orchestrator only trusts the file.

```json
{"protocol": 1, "version": "0.2", "ready": true, "why_not": "", "model": "Qwen4 35B", "results": "C:\\...\\PeekaBug\\data\\checks",
 "card": {"free": true, "used_by": ""}, "seconds_per_task": 0}
```

- `seconds_per_task` is 0 until PeekaBug has measured it for this kind of check. The page then shows no estimate.
- `model` is always the local Qwen4, whatever is chosen in PeekaBug's window.
- `card.free` is also false while PeekaBug's own window runs an analysis or a model test, and the window refuses to start one while a
  check runs. PeekaBug keeps the two apart with a lock of its own, so that one never releases the card under the other.

## The order
The orchestrator writes `.orch\CHECK_ORDER.json` (UTF-8 without BOM, kept out of git). PeekaBug does not need to know the format of `plan.json`.

```json
{
  "protocol": 1,
  "id": "20261224-134500-3f9a1c",
  "project": {"name": "Demo", "root": "C:\\...\\Demo", "head": "<commit>"},
  "goal": "the goal of the project",
  "note": "the user's own note to the planner, or empty",
  "milestones": [{
    "id": "M3", "title": "Two players",
    "tasks": [{
      "id": "M3.T2", "title": "...", "prompt": "...", "done_when": "...",
      "files": ["src/input.js"], "commit": "<commit that finished it, or empty>",
      "later": [{"id": "M7.T1", "title": "...", "prompt": "...", "done_when": "...", "files": ["src/input.js"], "why": "named"}]
    }]
  }]
}
```

- Only tasks with status `done`, in finished milestones. The id uses only letters, digits, `_` and `-`.
- All paths are relative to `root` and written with `/`. The orchestrator normalises them first, since some plans use `\`; otherwise later
  tasks are lost. PeekaBug refuses a path outside `root`.
- `later` holds all later finished tasks, oldest first, that touch one of the same files. `why` is `named` when the task lists the file, and
  `changed` when only its commit does (a task's commit starts with its id). See "Changed on purpose".
- The code to judge is the one in the project folder. There is no field for a cloud model: this way of starting never uses one.

## The result
PeekaBug writes `data\checks\<id>.json` and swaps it in whole, so a reader never sees half a file. It is written for the first time
before the model is loaded, then after every task, and at least every 30 seconds (`at`).

```json
{
  "protocol": 1, "id": "20261224-134500-3f9a1c", "state": "working", "error": "",
  "pid": 1234, "started": 1798116300.0, "at": 1798116420.0,
  "model": "Qwen4 35B", "head": "<commit>", "seconds_left": 1500,
  "now": {"task": "M3.T2", "step": "reads the code"},
  "tasks": [{
    "id": "M3.T2", "state": "done", "why": "", "seconds": 124,
    "files": {"src/input.js": "<fingerprint>"},
    "requirements": [{
      "id": "M3.T2-1", "quote": "the words of the order, copied", "requirement": "in English",
      "verdict": "missing", "file": "src/input.js", "line": 112, "code": ["..."], "first": 108,
      "reason": "in English", "checked": true, "replaced_by": ""
    }]
  }]
}
```

| Field | Values |
|---|---|
| `state` | `working`, `done`, `stopped`, `error` |
| task `state` | `waiting`, `working`, `done`, `skipped` (with `why`), `failed` (with `why`) |
| `verdict` | `met`, `missing`, `unsure`, `replaced` (with the later task in `replaced_by`) |

- `missing` is only used when a second question could not disprove it (`checked: true`). Otherwise it is `unsure`.
- **`met` is not proof.** It means that the model found no gap, and it has called a requirement met that really fails. The page says "no gap
  found", never "fulfilled".
- A file that no longer exists: `replaced` when a later task orders it, otherwise `unsure`. Never `missing` only because the file is gone.
- `now.step` says when the model is loading, and `at` is kept fresh meanwhile. `seconds_left` is 0 when it is not known.
- A `quote` that is not in the order word for word (spaces apart) makes the requirement `unsure`.
- What was not checked is always said: a task with only documents or tests is `skipped`, and an unreadable answer is `failed`.
  The page must never show those as met.
- All text is untrusted and is escaped by the one who shows it.

## Changed on purpose
An old task is often followed by one that changes the same file. In one real project, a later task
names the same code file for 80 of the 104 finished tasks with code. So "the
code no longer does what the order says" is often right and wanted. PeekaBug gets those tasks in `later` and answers `replaced`
when one of them orders the change.

- The texts can be long: in two real projects the median for a task is 10,000 to 13,000 characters, and the largest about 100,000. PeekaBug may
  shorten them or choose among them. A `missing` that was not held against all of `later` becomes `unsure`, and `reason` says so.
- Not covered: changes made outside the orchestrator, and code that was moved to a file the old task does not name.

**This is the largest risk of false alarms, and the trial so far does not cover it.**

## When may what start?
The orchestrator runs one project at a time. A check counts as one, for every project:

| Situation | Check button | Start button |
|---|---|---|
| Nothing runs | active | active |
| A project runs, waits for an answer or is starting | off, with the reason | as today |
| A check runs | off, on every project | off, on every project; "Stop check" is shown |
| PeekaBug says that the card is in use | off, with the reason | as today |
| Changed outside the orchestrator, not reviewed | active: reading does no harm | off, as today |

- **The server decides, not the page.** The same test is made in `/api/start`, in the queue (it waits until the check is over) and in
  `orchestrator.py run`, so that a start from a terminal cannot slip past.
- A check runs when `state` is `working` and the process with that `pid` lives and is not newer than `started` (as `run_alive()`). A crash
  therefore never locks a project: the page says that the check was interrupted and offers to go on.
- `at` older than 3 minutes while the process lives: the page says that it does not answer. The user can press stop.
- A file that changes during the check makes the result of its tasks out of date. The page marks a result when `head` or a file has changed.

## From finding to task
Nothing becomes a task by itself. The user ticks the findings to use, and each becomes a wish (`wish_edit`), at most 1,500 characters:
task, quote, file and line, reason, and "check first that it is true". The planner puts it in the next milestone, which the user approves
as always. "Not a problem" hides a finding, also in later checks, as long as task and quote are the same. The orchestrator keeps
these choices in `.orch\CHECKS.json`.

## Before it is built
PeekaBug's trial (`tools/goal_trial.py`) shows one file from the commit that finished the task. The real check reads several files in today's
code. Measure first, on finished tasks from real projects, judged by hand:

1. **False alarms: today's code with `later`**, on at least 20 old tasks. At most 1 in 5 of the shown `missing` may be a false alarm. Few may be
   shown, so also count the false alarms per task.
2. **Gaps found:** remove known requirements from today's code, in memory only, and count how many are found. A check that says nothing has
   no false alarms either.
3. **The quote:** how often is it not word for word? Each such miss becomes `unsure`, and the trial so far has not asked for a quote.
4. **Several files in one task**: how many fit in one question, and is anything missed when they are split?
5. **The time per task** with several files, for the estimate on the page.

If the first two cannot be met, the check should only offer the newest milestones, or not be built.

## Order of work
1. PeekaBug: the measurements above.
2. PeekaBug: the `check` commands, with a fake model in the tests.
3. Orchestrator: the button, the locks and the pages, tested against a fake PeekaBug that writes the files described here.
4. Both together on one small finished milestone.

A change to this agreement raises `protocol`, and both programs say so clearly when the numbers differ.
