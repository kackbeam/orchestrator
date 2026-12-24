# Milestone check: agreement between the orchestrator and PeekaBug

Status: **approved by the user 2026-12-24, not built.** The measurements in "Before it is built" come first. Sketch of the page: `milestone-check-sketch.html` (open it in a browser).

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
| `stop --id ID` | Asks a running check to stop. It releases the graphics card and ends within 30 seconds |
| `resume --id ID` | Goes on with a stopped or interrupted check. Finished tasks are kept when their files are unchanged |

Exit codes: 0 done or stopped as asked, 1 unexpected error, 2 the order cannot be used, 3 the graphics card is in use. The result
file has the same in `state` and `error`; the orchestrator only trusts the file.

```json
{"protocol": 1, "version": "0.2", "ready": true, "why_not": "", "model": "Qwen4 35B", "results": "C:\\...\\PeekaBug\\data\\checks",
 "card": {"free": true, "used_by": ""}, "seconds_per_task": 115}
```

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
      "later": [{"id": "M7.T1", "title": "...", "prompt": "...", "done_when": "...", "files": ["src/input.js"]}]
    }]
  }]
}
```

- Only tasks with status `done`, in finished milestones. The id uses only letters, digits, `_` and `-`.
- `later` holds the later finished tasks that name one of the same files. See "Changed on purpose".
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
- A `quote` that is not in the order word for word (spaces apart) makes the requirement `unsure`.
- What was not checked is always said: a task with only documents or tests is `skipped`, and an unreadable answer is `failed`.
  The page must never show those as met.
- All text is untrusted and is escaped by the one who shows it.

## Changed on purpose
An old task is often followed by one that changes the same file. In one real project, a later task
names the same code file for 80 of the 104 finished tasks with code. So "the
code no longer does what the order says" is often right and wanted. PeekaBug gets those tasks in `later` and answers `replaced`
when one of them orders the change. **This is the largest risk of false alarms, and the trial so far does not cover it.**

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

1. **Today's code with `later`**, on at least 10 old tasks. At most 1 in 5 of the shown `missing` may be a false alarm.
2. **Several files in one task**: how many fit in one question, and is anything missed when they are split?
3. **The time per task** with several files, for the estimate on the page.

If the first cannot be met, the check should only offer the newest milestones, or not be built.

## Order of work
1. PeekaBug: the measurements above.
2. PeekaBug: the `check` commands, with a fake model in the tests.
3. Orchestrator: the button, the locks and the pages, tested against a fake PeekaBug that writes the files described here.
4. Both together on one small finished milestone.

A change to this agreement raises `protocol`, and both programs say so clearly when the numbers differ.
