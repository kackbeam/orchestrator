# Lessons learned (bugs we hit)

Why the code is as it is. Read this before changing the worker, the cloud calls, the test bridge or the reviews.

- Test commands in a plan must be real PowerShell commands, not prose ("-> OK, eller ..."). Chain with `; if ($LASTEXITCODE -ne 0) { exit 1 }`.
- A task failed three times on `python a.py && python b.py`: the review saw the cause after the first attempt, but "retry" could only send the worker a note, and only "split" could give a new test. Now `ps_chain()` rewrites `&&`, `ready_test()` lets PowerShell's own parser read the command before the worker starts and asks the planner for a new one (at most twice, and the task goes on whatever it answers), and "retry" has `fixed_test`. The bad commands came from "split": `REVIEW_SYSTEM` did not have the planner's rules for a test. After a cmdlet like `cd`, `$LASTEXITCODE` is empty, so the chain uses `$?` there.
- The first real new command from `ready_test()` could run but never pass: 40 checks in one line, one of them that `git status` shows a change in a report under a git-ignored folder, and every one ended in a silent `exit 1`. Five runs of 5-13 minutes failed with no output, and the fail review guessed at ports and clean-up. Now `test_problem()` also asks `git check-ignore` about the paths given to `git diff` and `git status`, and `TEST_COMMAND_RULES` is in all three prompts where the planner writes a test: short, cheap checks first, say what failed.
  The first version said only "do not search a report for a list of words", and the next command then checked just that the report existed, though
  done_when named seven results in it. The rules now say that the test must fail when anything in done_when is missing.
- A given-up task is put away with `git stash -u`, which leaves files git ignores. A project ignored `findings/`, so the report
  of an APK built by a failed task stayed while the APK itself was rolled back. The split task's test compared the two and failed
  three times the same way: the worker kept rewriting the test, though the reports were wrong. `put_away_reports()` now moves the
  ignored files under `findings/` written since the task started to `.orch/rolled-back/` (by mtime, no snapshot needed), and
  the split's new tasks are told in their prompt. A missing report makes the next test say so; a wrong one misleads the worker.
- `settings.json` must be written without a BOM, or it is silently ignored.
- When patching `orchestrator.py` by script, check that no class or function ends up defined twice (the last copy wins in Python).
- `subprocess.run(timeout=…)` with captured output waits for child processes on Windows. Use `run_capped()` for commands that may start other programs.
- One bad log line must not stop the page's status poll (that showed as "ingen forbindelse").
- Free NVIDIA endpoints are often slow or down (`DEGRADED`, 404 "Function not found for account", 504). The worker falls back to DeepSeek; the NVIDIA planner has a 5-minute timeout.
- Gemini signs its tool calls and refuses the next request without the signature; dsh sends it back by itself. Google rejects standard keys without a restriction, so an old key may have to be limited to the Gemini API in AI Studio.
- Gemini's free tier refuses a call with 429 at its limit per minute, and dsh then ends the whole attempt. `MinuteLimit` in `liveproxy.py` learns the limit from the refusal (`gemini_refusal()` in `orchestrator.py`) and waits inside the same call. The pause counts neither as a silent call (`stall_s`) nor as the model's own time. The limit is per model and key, so a planner, a review or a second run on the same model also uses it up: that is why one call is kept to spare, and why a refusal is asked again. With `ORCH_NO_LIVE` there is no proxy and no pause.
- OpenCode Go refuses a call without the header `x-opencode-session` (400 `MissingSessionID`) and one with Python's own User-Agent (403, "error code: 1010"). `provider_headers()` in `orch_common.py` gives both. dsh sends neither, so its calls must go through `liveproxy.py`, also with `ORCH_NO_LIVE`. Each attempt and each subagent has its own random id.
- When two names get an `ALIAS` in `worker_lessons.py`, their histories must not just be added up: 64 tasks that never had the DeepSeek rules, and that no judge had checked for them, would have counted as "the fault did not come back" and turned four rules green. `own_cases()` leaves them out.
- OpenCode Go's `deepseek-v4.1-flash` is the model DeepSeek calls `deepseek-flash`. The name alone must tell the provider, so `model_provider()` and `isGo()` on the page look for Go's names before `deepseek-`; Go's `deepseek-v4-pro` is left out, as DeepSeek has the same name. What Go answers when a limit is reached has not been seen yet: `QUOTA_RE` knows 429 and the likely words. Check it the first time it happens.
- OpenCode Go's prices and calls per 5 hours are written by hand in `GO_PRICES` (`orch_common.py`), from opencode.ai/console/go (buttons Pricing and Limits; the page needs a browser). There is no API for them, so check them when a model is added. Rank by calls, not by token price: MiMo's tokens cost less than DeepSeek V4.1 Flash's, but its lower limit makes the subscription last shorter.
- NVIDIA can also be up but very slow (over a minute before the first word of each call, nothing from the cache), which looks like a task that is too big. `slow_cloud()` moves the task to another model; the log line starts with 🐢.
- dsh's own events say that a subagent was started and what it answered, but not what it does. Only the live proxy sees its calls. How many may work at a time is set in the overlay (`subagent_patch`): one on the local model, three in the cloud.
- Subagents in the cloud for a local worker (`ORCH_SUBAGENTS=cloud`): `helper_route()` gives `LiveProxy.helpers` a `Route`, and the proxy sends the subagents' calls there. dsh can do it too (`agentOptions` with `provider` and `model` on `tool-subagent`), but then the calls would go around the proxy that knows them, and there would be no way back to the local model when the cloud fails. Tried on 2026-12-30 with a made-up local worker and real hy4-flash: two at a time, 10-12 s each, right answers. Whether it makes a real task faster is not measured yet.
- "You can use a subagent" was not enough: of the first four attempts that had the text, one used it, and only to run the long test four times. Since 2026-12-24 the text (`SUBAGENT_TXT`) says must above about 8 files, and never for the test. Whether that saves context is not measured yet.
- `claude` is a `.cmd` file on Windows, and cmd.exe cuts the command line at the first line break. `--system-prompt` with several lines gave Claude
  only the first one, and every option after it was lost (`--model`, `--effort`, `--output-format`). Nothing failed: the answers were only
  worse, and came as bare JSON without a token count. Long or multi-line text goes to a command on stdin or in a file, never as an argument.
- Tools that are scripts are out of a subagent's reach, as it has no shell. In a machine code project it could therefore do nothing: `ghidra.py`
  is a script, and `facts.json` is one long line. So the import saves the code as files (`save_code()` in `reverse_template/tools/ghidra.py`).
  Starting Ghidra takes 7-10 s, decompiling 614 functions about 5 s more: never start it for one function when all can be done at once.
- The worker's prompt has the first 600 characters of the goal. What a worker must know goes in the prompt by itself, not further down in the
  goal (`split_goal()` in `report_review.py`, for reverse engineering projects). The markers it looks for stand in `reverse_template/goal.md`.
- A subagent can only read and search (`HELPER_TOOLS` in `liveproxy.py`). The rule in the prompt did not hold: on 2026-12-24 a worker sent two of three to write files. dsh has no setting for it: a subagent gets the worker's sandbox mode and tools. So the proxy takes the other tools out of its requests, and turns a call to one of them into a message. There is no list of forbidden commands, because `python -c` can write anything: the shell is gone as a whole. A subagent is known by its task (`_agent_of`) or by dsh's own words in its `<system-reminder>` (`HELPER_MARK`); check those words after a dsh update, for example with real dsh against a fake model server.
- A reminder after 8 files did not help either (0 of 5 attempts on 2026-12-24), and the worker was right: the planner names the files in the task, and those were most of the 8. So `named_in_task()` leaves them out. Precise tasks seldom need a subagent; do not push harder. The real waste was large files read whole (`read` takes 2000 lines without `limit`): dsh pruned them from the context (`compaction/prune` in its session file), and they were read again. `BIG_FILE_TXT` is against that; its effect is not measured yet.
- Do subagents need a shell or git? Checked on 2026-12-26 in the saved dsh sessions of 148 of them (12 from before the lock, 136 after), nearly all from
  CastArkade: hardly ever, so the lock stays as it is. In normal tasks (41 scouts, 47 of the worker's own) 12 of 88 thought of a command, and 3 answers had
  a real gap: `git log`, a 7z file, the size of an image. M17.T4 was the exception: about 30 of its 48 wanted a command, about 20 of them `git status` or
  `git diff`, but most of them only checked finished work. Only 6 calls were blocked: 4 git, 1 file hash, 1 write. Before the lock, 5 of 12 only ran
  tests, and two others used the shell 64 times, mostly to read and search. If the need grows, let the orchestrator write `git status` and `git diff` to
  a file that they can read; do not give them a shell. The counts come from a text search in their reasoning (M17.T4 is an estimate), so a gap nobody
  wrote down is not in them. The sessions are in `~/.dsh/sessions` (`.jsonl.zstd`; Node's `zlib.zstdDecompressSync` reads them).
- DeepSeek as the model in Claude Code instead of dsh gains too little to build in. Measured on 2026-12-26 with `deepseek-flash`, thinking high, W4-W6 three times
  in each: both passed all visible and hidden tests at the first attempt (score 96 in dsh, 97 in Claude Code) in the same time (47 and 45 s), but Claude Code cost
  about 50 % more ($0.0098 against $0.0066 a task): its first call alone is about 15,000 tokens. It also ran without a sandbox. It works through
  `https://api.deepseek.com/anthropic` (`ANTHROPIC_BASE_URL`); give it an empty `CLAUDE_CONFIG_DIR` and `claudeMdExcludes`, so the user's own rules are not
  sent along. The tasks were too easy to tell the two apart, and neither sent out a subagent, so this says nothing about large tasks or helpers.
- When the user asks for subagents, where the message stands decides. In CastArkade on 2026-12-24 nearly every subagent the worker started by itself came after such a message, and with DeepSeek within about a minute of one written while it worked. One written just before the task (M18.T5) stood only in the prompt and gave none. Measured on the same small task: 0 of 3 with the message in the prompt only, 3 of 3 when `live_tip()` repeats it in every call. The other side: in M17.T4 the repeated message gave 46 helpers in an hour, most of them checking finished work, so the repeated text says to go on with the task once it has done what the message asks.
- The scout (`scout.py`) is off by default since 2026-12-26 (the user's decision, after the numbers below). Measured on 36 scouted tasks in CastArkade:
  82 % of the worker's reads before its first change were in files the scout's report already named; with deepseek-flash it read about as much
  before its first change with a scout as without (154 and 145 KB, 7 tasks each); in 1 of 36 did it change a file that only the scout had named.
  The price was about 48 s and 185k tokens read per task. The tasks were not the same with and without, so a small gain cannot be ruled out.
  It was also off for a few hours on 2026-12-24: then no subagent ran, the crew stood still, and the user took it for a bug. That is to be expected.
- What makes the worker send out subagents by itself is the user's own words, not `SUBAGENT_TXT`. Same project, up to 2026-12-26: without a rule from
  the user 3 of 27 attempts did, all after a message from the user. With "use sub_agent for read and search" in the extra rules
  (`worker_extra_rules`) it was 14 of 15 with hy4-flash and 8 of 21 with deepseek-v4.1-flash, and its reasoning names the rule. While the subagent works,
  deepseek-v4.1-flash mostly goes on by itself (10 of 12) and hy4-flash waits with `wait_agent` (34 of 36). Whether the worker's own subagents help is not
  shown: in M23.T7 the worker read much the same files as its helper, at the same time. The user took the rule out on 2026-12-26 to compare.
- A local model gets no scout (`is_cloud()` in `scout_report()`, the user's decision on 2026-12-26). On 2026-12-25 (Strata, Qwen4 35B, thinking high) each call took 45 to 90 seconds, so the 6 minutes that are plenty in the cloud ended in its fifth call of eight, and the worker had waited for nothing. Longer limits for local models were tried for a day, but then the worker waits minutes for a report that has not been shown to help. The limit in time (`out_of_time()` in `liveproxy.py`) still holds in the cloud.
- dsh prunes the context when it passes window - `maxTokens` - `headroomTokens`, so the room for an answer decides how much the worker can remember. With DeepSeek's 131072 that was 90k of 262k (seen exactly so in M17.T2 to T4 on 2026-12-24, a drop every 16 steps against every 42 with 65536). The worker therefore has its own `worker_max_tokens`; do not give it the planner's.
- dsh from npm is not the same as dsh in the desktop app: the app carries DeepSeek's own patch of the model adapter (pi-ai), npm does not. Without it Gemini's signatures are not sent back, so do not point `DSH_CMD` at an npm install. Tried with 0.3.0-rc.5 on 2026-12-23; with the patch, everything the orchestrator uses worked.
- The desktop app was updated from 0.2.2-rc.5 to 0.3.0-rc.5 on 2026-12-24; the local and the cloud overlay, a tool call and the 22 worker tools (now with `apply_patch`) were checked against a fake model server. An update replaces the dsh the worker runs, so stop the project and the dsh web page first. Plugins belong in the `desktop` and `web` profiles, never in `headless`: that is the worker's.
- A worker model may take a message in a tool result for injected text and refuse it, quite rightly. The prompt therefore tells
  it a code that is new for each attempt (`TIP_CODE`), and only a message with that code is from the user. The user's messages
  outrank the task; a planner's automatic tip (`"by": "planner"` in `TIPS.json`) does not. A message that is not followed is
  reported with "BESKED <nummer> IKKE FULGT:", which gives a push and a red line under 📝 Tip.
- A cloud call can go silent for ever in the middle of an answer, and neither dsh nor the proxy gave up. After `ORCH_STALL_S`
  (300 s, 0 = never) the proxy asks again; the second time in a row the task moves to another model. Never for local models:
  they are silent for minutes while they write a whole file.
- The guard's early look (`guard_early`, 2026-12-28) runs in the test bridge before the test review, and both answers go in the same reply: a second
  test run only for the guard could cost 20 minutes. It stages the change in a copy of the index (`GIT_INDEX`, per thread, as the main thread uses git
  meanwhile), so the worker's own `git status` is untouched. Why: from 2026-12-22 the guard caused 3 of 28 extra attempts (10, 20 and 47 minutes).
- The test review gives the worker findings at most twice (`REVIEW_ROUNDS`): the second time only those that are still there
  ("again"). New ones wait for the milestone review.
- The worker may stop waiting for a test it ordered (`job_kill`), and the bridge used to run it to the end with the next order
  behind it (7 min once). `koer_test.py` now gives a sign of life (`alive-<id>.txt`); a test nobody waits for is stopped when a new
  one is ordered, or answers the new order if the files are the same (`TestBridge._dropped`). Without a new order it runs on:
  the worker may still fetch it with `--vent`. `--vent` without a number, or with a wrong one, used to order a new test, which stopped
  one that had run for 9 of its 11 minutes. Now it waits for the test ordered last, and never orders one.
- A test run by the worker that passed is reused by the final check when nothing changed, and the worker did not
  change files while it ran (`worker_acts`; files the test itself writes do not count). `ORCH_TEST_REUSE=0` turns it off.
- `orchestrator.py tip` has no `PLANNER_LIVE_DIR`, so a Claude call there is not streamed unless `on_event` is given. Seen with 🔎 Find årsagen
  (2026-12-26): the steps never showed, and Stop threw the answer away but let Claude work on. Measure a stop by the process, not by the page.
- The worker runs without dsh's `workflow`, `subagent_fork`, goal, `skill` and browser tools (`DSH_OFF`): they were as good as never used, but
  took about 2,600 tokens of every model call. dsh ignores an id the profile does not have.
- Does a learned rule work? Counting every task sent back says nothing about one rule: "Test hver værdi" went from 17 of 32 to 5 of 8 for reasons of all kinds. So a
  judge says which rule each new fault is against (`worker_lessons.measure`), without being told what came before the rule. Tried on 2026-12-26 on 52 tasks that
  were sent back: Claude Sonnet gave the same answer twice in 101 of 109 cases, and Sonnet and hy4-flash gave the same colour to 10 of the 11 rules that are counted in tasks;
  the last one was orange with one and red with the other. A big question is slow with a model that thinks a lot (hy4-flash: 3-4 minutes for 22 tasks, 1-2 for 8), hence at most
  8 faults per question and 3 questions per milestone. Two limits: a rule is written against the fault that was most common just then, so some of the drop would have
  come anyway, and a project that changes judge compares two judges' views.
- **A red test after the milestone was stored but never told to the planner.** `summarize_milestone` runs all the milestone's tests again and saves the result in
  `doc_gate`; only Færdig-tjek read it. Seen on 2026-12-26: a task rewrote a function, and an earlier task's test looked for the old source line. The task's own test
  passed, the milestone was closed with a red test, and the next planner only got the review's findings. `last_review` now starts with `red_tests`. It covers the
  last finished milestone only: later milestones run their own tests, not the old ones.
- Two runs of the same project worked side by side on 2026-12-29: double commits, and the run that ended deleted the other one's `QUESTION.json`, so the page showed "running" and nothing to answer. The page only knew a run by `RUN.json`, and `kill_run()` deleted that file without checking that the process had died. What let the second start through that day was not proven. `run_lock.py` closes every such path, since the lock follows the process and not a file.
- dsh ends the attempt when one answer hits `maxTokens` (`final.reason.kind` = `max-tokens`), and the half tool call is thrown away. A worker read for 2 hours, wrote everything in one answer and saved nothing; the test then failed on something else. `cut_off()` tells the next attempt, and the test is skipped when nothing was saved. Rare: 2 of 876 attempts.
- A task replaced a placeholder screen, and the test of an earlier task in the same milestone still looked for the placeholder. Only the task's own test ran, so nothing saw it until the milestone's closing gate, after the documentation step. That step then blamed the new HANDOVER.md and tried three older texts, each run ending in the same red test. Now `run_earlier_tests()` runs the milestone's earlier tests after each task's own test, and `test_reads_docs()` keeps the new text when the red test cannot read analyse.md or HANDOVER.md. It answers True for anything unclear (a runner that searches a folder, a script it cannot find), so the undo still runs then. An earlier test that was already red when a task began will send that task back too; the note to the worker says the test may be outdated.
- 2026-12-31: Nemotron 3 Ultra wrote bash tests (`test -f`, `grep`, `tail`, `if [ ]; then fi`, `echo $?`) in 4-7 of 5-7 tasks although the planner prompt says Windows PowerShell 5.1. Another prompt line would not help, so `plan_milestone()` checks the plan with `unix_only()` and sends it back once (`linux_tests_note()`). `&&` is not on the list (`ps_chain()` rewrites it), nor `mkdir -p` and `cp -r`, which work in PowerShell 5.1 (tried). The model test (`bench.py`) uses the same check.

## A blocked subagent can loop for half an hour

A subagent may only read and search; `liveproxy.blocked_calls()` replaces any other call with a `Write-Output 'BLOKERET…'`
command. One subagent (asked to check a test) took the message as a hint to try again: 327 blocked calls in 29 minutes,
in the end calling the block command itself. The worker waited the whole time. Now the proxy counts a subagent's blocked calls,
and after `HELPER_BLOCKS_MAX` (3) `out_of_time()` is true, so its next request gets `tool_choice: none` and the answer-now note.

