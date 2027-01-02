# Orchestrator <a href="README.md"><img src="docs/flags/gb.svg" align="right" height="22" alt="English" title="English"></a> <a href="README.da.md"><img src="docs/flags/dk.svg" align="right" height="22" alt="Dansk" title="Dansk"></a>

**A "taskmaster" for AI coding agents.** You write a goal for a project. The orchestrator
splits the goal into milestones and small tasks, and hands each task to a coding agent with
a fresh, empty context. It then runs the task's test itself, commits to git when the test
passes, and asks you at every milestone.

It is built to run for many hours unattended, e.g. overnight, on a local model (Ollama), in
the cloud (DeepSeek) or a mix. You follow along and answer from your phone.

> What's new: [CHANGELOG.md](CHANGELOG.md) (What's new).
> The user interface and the full manual ([BRUG.md](BRUG.md)) are in Danish. This page is
> the English overview; the full English documentation is in the
> 📖 **[wiki](https://github.com/kackbeam/orchestrator/wiki)**. *[Læs på dansk](README.da.md).*

![Home on a computer: status, gauges, milestone, news and what the worker does now](docs/screenshots/desktop-home.png)

<p align="center">
  <img src="docs/screenshots/phone-home.png" width="32%" alt="Home on the phone: status, gauges, milestone and buttons">
  <img src="docs/screenshots/phone-plan.png" width="32%" alt="Plan on the phone">
  <img src="docs/screenshots/phone-live.png" width="32%" alt="Live view on the phone">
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
    G[Goal file: mål.md] --> P[Planner<br/>DeepSeek / NVIDIA / Gemini / OpenCode Go / Claude / local]
    P -->|one milestone with 2-8 tasks| A{You approve<br/>or correct}
    A -->|corrections| P
    A -->|yes| W[Worker<br/>dsh, Claude or Antigravity, fresh context]
    W --> T[The orchestrator runs the task's test]
    T -->|fails| R[New attempt with the failure<br/>or escalation to the cloud]
    R --> W
    T -->|passes| V[Test review + cheat guard]
    V -->|ok| C[git commit]
    V -->|suspicious| J{Judge}
    J -->|clear| C
    J -->|send back| W
    J -->|in doubt| A2{You decide}
    A2 --> C
    C -->|next task| W
    C -->|milestone done| M[Milestone review,<br/>analyse.md + HANDOVER.md]
    M --> P
```

1. **Planning.** The planner reads the goal, `HANDOVER.md`, `analyse.md`, the git log and
   earlier runs. It proposes **one milestone at a time** with 2-8 small tasks. Each task has
   a prompt, the files it may touch, a test command and a "done when". Your standing
   instructions (**🧭 Stående instrukser** under ⚙ › Kørsel, saved in `.orch/USER_NOTE.txt`) are
   included every time.
2. **Approval.** You answer yes, stop, or write corrections, and it plans again. The planner sees its previous proposal and all earlier corrections, and changes only what the correction asks for.
3. **Execution.** Each task runs in a new worker session with an empty context. With the dsh worker, the worker can send a helper subagent with its own empty context to look something up in many files; a helper can only read and search, with no shell and nothing that writes. Its model calls show in Log and Live with 🧩, and at most one runs at a time locally (up to three in the cloud). Under ⚙ and on the Crew tab (only with the dsh worker) the worker's own subagents have three choices: off (the worker gets no subagent tools and no rule about them), same model (the worker's own model), or ☁ Sky: with a local worker, its subagents run on the chosen cloud worker model, up to three at once, while it works on; the files they read are sent to the cloud, and they fall back to the worker's own model when the cloud is off or does not answer. A worker that has read 8 files the task does not name, without a helper, gets one reminder while it works. It is also told to search large files first and read only the lines it needs. With `ORCH_SCOUT=1` (off by default) the orchestrator sends out a helper itself before a big task (its files hold 50 KB of text or more): it finds the places to change, and its short list goes into the worker's prompt. The scout is only sent out when the worker's model is in the cloud (it must answer after 3 minutes and has 6 minutes in all); with a local model the worker starts at once, though a report that is already made is still used. The scout can be turned on and off under ⚙ and with a switch on the Crew tab (only with the dsh worker).
4. **Test.** The orchestrator runs the test itself. If it passes, the tests of the
   milestone's earlier tasks run too, so a task that breaks an older test goes back to the
   worker at once (`ORCH_EARLIER_TESTS=0` turns it off). Then the changes are reviewed
   and committed.
5. **Failure.** The worker gets a new attempt with the test failure. If it fails again, a
   stronger cloud model can take over, or the planner splits the task, skips it or asks you.
   If Claude Code is installed, Claude can also take over after a number of failures
   (default 3).
6. **Documentation.** When a milestone is done, its diff is reviewed. Commits made outside
   the orchestrator meanwhile (by you or another session) do not count as the milestone's
   work: the reviewer is told they are yours and out of scope, and files only they changed
   are left out. The planner then writes the milestone's section in `analyse.md` (an existing
   section for the same milestone is replaced, so there are no duplicates) and only what
   changed in `HANDOVER.md`: the milestone's section, corrected general sections and the next
   steps; all other text stays word for word. Afterwards the
   milestone's whole gate runs again; a test that fails is tried once more before the new
   text is blamed, so a test that fails only now and then does not cost the new text. A red
   test whose command and scripts never mention `analyse.md`, `HANDOVER.md` or `*.md` is
   not the documentation's fault, so the new text stays. If the new text breaks the gate,
   the old text is put back, and that is noted in the commit message and sent as a push.
   Then the next milestone is planned.

All state lives in `<project>/.orch/`. You can stop at any time and continue later where you
left off.

## Features

| | |
|---|---|
| 🧭 **Milestone by milestone** | The planner only plans the next step and uses what actually happened. |
| 🧪 **The test decides** | A task is only done when the orchestrator's own run of the test passes. If the worker just passed it via the test bridge and nothing changed since, that run is reused. |
| 🧪 **Run a milestone's test again** | On a milestone with a passed test, the Plan tab's **🧪 Milepælens test** card runs its last passed test (usually the combined gate) or all its passed tests again, outside the sandbox. It shows each test's result and output and the files the test changed without committing, and can be stopped. A run started meanwhile waits for the test. |
| 🔁 **Retries and escalation** | After 2 local failures, the cloud worker can take over and build on the changes. If Claude Code is installed, Claude can also take over (default after 3 failures, chosen under ⚙). A new attempt gets a handover made from the previous attempt's log (files changed and read, last commands, last words and what is uncommitted), without a model call. |
| ☁️ **Local, cloud or mixed** | Ollama, [Strata](#strata-as-local-worker) or [Neutrino](#neutrino-as-local-worker) model locally, DeepSeek in the cloud, NVIDIA NIM, Google Gemini or OpenCode Go as cloud worker or planner, or cloud only (`--cloud-only`). If NVIDIA, Gemini or OpenCode Go is down (or the Go limit is reached), the cloud worker switches to DeepSeek for the rest of the run; an OpenCode Go planner also lets DeepSeek plan while its limit is reached. If a cloud model makes the worker wait a minute or more several calls in a row, the task moves to another model that costs nothing extra, then local Strata, and only then paid DeepSeek. A cloud call that gives nothing new for 5 minutes is restarted; when it does so twice in a row, the task moves to another model the same way. A cloud model whose quota is used up (HTTP 429) likewise moves the task to another model from the pool, else DeepSeek, and the attempt does not count. A Gemini worker waits at the limit per minute instead: the live proxy learns the limit from the refusal and spreads the calls. If a cloud answer is cut off at the model's ceiling, the next attempt on that task thinks one step lower (never off); a new task starts at the chosen level. A planner or review call whose answer is cut off at the ceiling is asked again one thinking level lower (never off), from the level in use or the model's standard (high when unknown). |
| 🟠 **Claude Code as worker** | Choose Claude (Opus or Haiku) as the worker for every task: it runs on your Claude subscription, with no API cost. DeepSeek is then only used for reviews. If the subscription limit is reached, the run waits; if Claude isn't signed in, it asks you. |
| ◆ **Antigravity as worker** | Choose Google Antigravity (`agy`) as the worker for every task (`--worker antigravity`): it runs on your Antigravity account, without the sandbox, and can run the test itself. In the worker picker its group lists the Gemini models (Helium, Neon, Carbon and Hydrogen), with Gemini Helium (Medium) as the default and `agy_model` / `ORCH_AGY_MODEL` as the choice. Helium is on the free tier; Neon and Carbon need a paid Google AI Pro plan. Claude via Antigravity is not offered. Its tool calls and step list show in Live and To-do. |
| 🕵️ **Cheat guard** | Stops if test files are changed without permission, a test is deleted (also one the task lists) or renamed away, turned off or loses all its checks, or diagnostic/mock code shows up. A judge settles the clear cases itself: the model chosen for the guard, else the planner (or Claude when the planner is local); a local judge can only recommend. It commits or sends the change back without waiting for you, and asks you in doubt. When the worker's test passes in the test bridge, the worker is told at once what the guard will react to, once per task and without a model call; the guard before the commit is unchanged. |
| 🔍 **Review** | New tests are reviewed as soon as they pass, while the worker still has the task in mind, by DeepSeek (with a DeepSeek model of its own if chosen), Claude, NVIDIA, Gemini, OpenCode Go or a local model. A finding the worker did not solve is sent back once more; findings that are new then wait for the milestone review. The test and failure reviews are told the user's messages to the worker. In reverse engineering projects the analysis reports are reviewed against the code too (on in new projects). A model also reviews every finished milestone (DeepSeek by default) and a worker that goes in circles. Each review job can have its own model, chosen under ⚙ → Kontrol or by clicking its line in the header: milestone, failed test (also circles), worker score and the guard's judge. Without a choice everything is as before. A finding only counts as important if it says when the problem happens; the milestone review also gets the changed files in full, as far as there is room, the program first and tests, data and documents last. |
| 🔧 **New work or repairs** | The Plan tab shows how much of the time went to new work and how much to repairing earlier work. After two repair milestones in a row the planner is told to move the goal forward, and you are warned if it doesn't. |
| ⭐ **Worker score** | After each milestone the worker model gets a short review and a 1–10 score, shown in the Plan tab with the counted facts behind it, in the question when the milestone is done, and under ⚙ (models in practice) with each milestone's score and review in a foldable list. Claude grades it by default (`ORCH_WORKER_SCORE`, or under ⚙); another model can be chosen for the score, and a project that keeps everything local gets a score calculated from the numbers unless a local judge is chosen. The judge sees the worker's whole summary and is told when nobody reviewed the work; scores from unreviewed milestones are kept apart from reviewed ones in the average, and a calculated score only counts for a model no judge has graded. The model's average across all projects is shown next to it in the worker lists. The **⭐ Reviews** tab lists every model's scores with every review across all projects, newest first, filtered by model, project or scores under 6. |
| 🎓 **Learned rules** | When the test review, or the report review in reverse engineering projects, keeps sending the worker model's tasks back for the same kind of fault (at least three tasks from two milestones), or the same weakness shows up in the model's review in at least two milestones, a short rule against it is suggested. A rule may sharpen one of the worker's fixed rules, but never loosen one; a rule that names a file, an identifier, a milestone or a project's own term, or uses an example from a project, is refused. A rule can be limited to reverse engineering or firmware tasks. A rule is only used after you approve it under **Mere** → 🎓 Worker-regler, then follows the model into every project, regardless of context size or where it runs (Ollama, Strata or cloud); `deepseek-v4.1-flash` on OpenCode Go is `deepseek-flash` and shares its rules. After each milestone a judge says which of the new faults the rules were written against, so every rule gets a colour: 🟢 its fault comes at most half as often as before, 🟠 a little less often, 🔴 as often or more, ⚪ too early to tell (under 10 tasks, or 5 milestones, after the rule). The colour is a hint, not proof, and no rule is removed by itself. Turned off under ⚙ → Kontrol; the model test never uses them. |
| 📱 **Phone web view** | The phone has a dashboard of its own: **Hjem** (home) gathers the status, three gauges (worker, planner, VRAM), the milestone, the crew, the buttons and the latest news; the tabs at the bottom are Hjem, Plan, Arbejde (work: Log, Live, Overvejelser and To-do), Crew and Mere (more: Reviews, Worker-regler, Orchestrator, System, Settings and the model test). Every other screen has the computer's dashboard: the tabs are a menu on the left, and Hjem shows it all on one screen. Swipe sideways on the phone to switch tab (left = next, right = previous). Under Arbejde, **Auto** (on by default) makes the phone follow the worker: after 10 seconds without a touch it shows 💭 Overvejelser while the worker thinks and Live while it writes or uses a tool. It also shows Log for two things only: a test outside the sandbox (and 10 seconds after the result) and the start of the next task; if you chose Log yourself, it stays. A tap turns it off, and the computer's side is unchanged. Important messages (errors, budget, going in circles, long tasks) are shown large (in the bottom bar on a computer, in Hjem on the phone) for 12 hours; tap to hide. |
| 👾 **Crew** | Three characters – BitCruncher, J-Rod and Boo – play the worker's subagents in the bottom bar while they work, at the top of the page, and in the log (the character's name on every row, and `agent · <name>` on the first and last). Each keeps its own numbers across all projects – subagents solved and failed, files opened, searches, tokens, times the guard caught it, tasks between midnight and 5 and the fastest task – and its numbers and level from before, rises in level with a title and earns badges; the **👾 Crew** tab shows each profile, with how long ago the character was last called or that it is at work now. Only for fun and uses no tokens: nothing changes what the run does or what a subagent is told. With the dsh worker the tab also has a switch for the scout before big tasks and a three-way choice for the worker's own subagents (off, same model, ☁ Sky); the tab also has a switch for **🔎 Find årsagen af sig selv** (whether Claude looks for the cause by itself after three equal failures, on by default). |
| 🔔 **Push notifications** | Notification via ntfy when it stops, asks something or gets stuck. |
| 🗂️ **Multiple projects** | One shared web page for all projects. Start and pause from the phone; while one project runs, Start is locked for the others. The page starts again by itself if it closes. |
| ➕ **Add a project** | **➕ Tilføj projekt** in the project picker puts a folder from the PC on the list (a folder with a plan as it is; any other folder gets a plan with your goal and becomes a git project if it is not one), or downloads one of your own GitHub repositories to its own folder. The GitHub list needs GitHub CLI (`gh`) signed in. |
| 🔍 **Review and show** | If a project was changed outside the orchestrator since its last run (commits or files), **Vis** (show) and **Start** are locked in the project list. "Review og vis" has the planner compare the open tasks and the milestones with those changes, and then the project can be started. You can pass the corrections on to the worker with one tap; the plan itself is not changed. |
| 🌉 **Test bridge** | The worker runs in a sandbox but can get the task's own test run outside it, e.g. for browser tests. |
| 👁️ **Image tool** | The worker can get a screenshot or a video described by a model, chosen on the Orchestrator tab: Qwen4 35B by default, the smaller Qwen 2.5 VL 7B in Ollama, or ☁ HY4 Flash on OpenCode Go; a video is sent as 8 single frames. HY4 Flash runs in the cloud (the image is sent there), and Qwen 2.5 VL 7B takes over when the cloud is off in the project, the key is missing, or HY4 Flash does not answer. A copy of what the model saw is kept in `.orch/logs/vision` (the newest 200 per project) with the question and the answer; click the 👁 line in the log to see it. An older line shows the project's file as it is now. |
| ⏸️ **Pause and resume** | Stop after the task, after the milestone or at a set time. `run` continues where it left off. |
| 💰 **Cost overview and budget cap** | Tokens and cost after every cloud call. With a daily budget, the rest of the day runs locally once it is spent. |
| 📝 **Tips to the worker** | Send a message from the web view; it outranks the task and goes into every model call of the attempt, also when it was written before the task started, and into later attempts. The repeated note tells the worker to move on with the task once it has done what the message asks. If the worker says it cannot follow it, you get a push and it shows under 📝 Tip. You can also ask the planner for one tip about the project; that tip does not outrank the task and is given once. A planner tip is sent to the worker as soon as it is ready; a tip that is not about the coding is only shown to you. While a task runs, asking the planner for a tip makes it check the worker instead: it sees the worker's latest steps, the changes and the test, and judges whether the worker is on track, stuck, going round in circles or off course. A worker on track gets no message; otherwise the tip is sent at once. |
| 🔎 **Find årsagen** | In the **📝 Tip** sheet, **🔎 Find årsagen** has Claude read the project's files, screenshots and the running task's test runs with read-only tools (no commands, no writing, no web, only files in the project folder) and say why the test fails, with evidence. Claude cannot change anything, and you read and can edit the message to the worker before you send it. It takes some minutes and is a larger call on your Claude subscription. When the same part of the test has failed three times in a row, Claude starts by itself, at most once per attempt for the same part and three times in all: a sure answer goes to the worker as advice from Claude (under the task and your messages), an unsure one gives a push, and a search that is stopped or no longer applies sends nothing. A search you start yourself never sends by itself. Off with `ORCH_AUTO_CAUSE=0` or the switch **🔎 Find årsagen af sig selv** on the Crew tab; a project that keeps everything local does not send it, unless Claude is the worker. |
| 🧭 **Ask the planner what to answer** | When the run waits for you, a button sends the question to the planner. It explains what happened, recommends an answer and marks that button. You still answer yourself. |
| 💡 **Feature wish** | Ask for a new feature from the web view or with `ønske`. The planner takes it into the next milestone with code, test and documentation; a planned wish is written into the goal. A wish there is no room for waits and comes along with the next milestone (up to three times in a row); one that cannot be done is put off with a push, so you can choose. **✨ Gør ønsket mere præcist** lets the planner turn a short wish into a precise order first, which you can change before you send it. |
| 🌅 **Morning report** | Push and a foldable card on the web view with the night's result: passed, failed, cost and whether anything is waiting. |
| 🧾 **Task details and timeline** | What passed and what failed, a line per step (test, review, guard, commit), each attempt with why the work was sent back, the test's own passing and failing lines and important review findings first, plus the commit diff, full test output, review and guard decisions, a timeline of the attempts and one of the milestones in Plan. File paths in the test lines, the attempts, the answer, the review and the test output are links that open the file. |
| 🎓 **Worker rules page** | Everything the worker is told in every task, on its own tab under **Mere** → 🎓 Worker-regler; the yellow number on Mere leads straight to it. Suggested rules stand at the top in their own section (add, edit, reject), and each says the rule is added to what the model already has – nothing is replaced. Below are the learned rules folded per model, the model in use unfolded first, with how many of the 8 places are taken; your own rules for the project with a switch each (an off rule stays saved, but the worker does not see it; in the settings it is a line that starts with # or //), which you can add, edit and delete; and the worker's fixed rules in a fold. |
| 📜 **Orchestrator tab** | Shows the latest worker prompts with the worker and model each attempt got (and whether the model changed), and lets you set the worker timeout, daily DeepSeek budget, milestone, test and report review, the worker score, learned rules, max ☁ tasks per milestone, cloud worker, worker thinking, a cloud model pool to pick from per cloud task and when Claude takes over as worker after failures. |
| 📄 **Documentation** | The **Dokumentation** tab shows a file tree of the project's and the orchestrator's doc files and wiki copies and reads each one: Markdown rendered, links between docs and pictures working, and a filter to find files. Only doc files can be read. |
| ⏭️ **Project queue** | Several projects in a queue that start by themselves when no other project runs. |
| 👆 **Answer from the push** | The question's choices (e.g. Yes / Commit) are buttons in the push, with one-time codes. |
| 🧪 **Model test** | Give planner and worker models the same test tasks, score them and compare them on a leaderboard. A table compares every tested model, and **Brug de bedste** (use the best) sets the best as planner and worker. While a test runs, the model's output and reasoning are shown in a big, auto-scrolling window. During a test it warns (log, push and a short explanation) if a worker model is quiet for 3 minutes or the log shows errors. |
| 📟 **Model status** | At the top of the page: the worker's latest tool call – the file and ± lines, or the command – with the same chips as in Live, or what it is doing in plain words, and a bar with a clock while it waits on a job. While the planner works, a large purple **🧠 PLANLÆGGER** button sits at the top of every tab with what it is doing and how long; while a reviewer works, a yellow button shows its name (e.g. **TEST REVIEW**, **WORKER REVIEW** or **SNYDVAGT**). Tap it to open the Plan tab, or the window that belongs to **🏁 Færdig-tjek** or the review of changes. On the right of the card, six rings: the worker's context, the planner's context in its latest call, the graphics card's load, temperature and memory (VRAM and RAM). On the phone, three rings: the worker's context, the planner's context in its latest call and VRAM. On every screen except a phone, a button for each who reviews the work (test, milestone, failure and worker reviewer, and the cheat guard) sits in the top bar on every tab, with the job above and the model below, and the one working right now is blue. Click a button to choose that reviewer's model; a choice the run has not taken yet shows in amber. Right-click a button to turn that reviewer off or on again; while it is off the button shows a red disc with a black bar, and the model it had comes back when it is turned on. |
| 🖥 **Right now and the big picture** | On Hjem (every screen except a phone): two cards. **📍 Lige nu** (right now) shows what the current task is doing, what is done, what is missing and what the worker is struggling with; it also gets the latest test run's output, so it can say why a test failed. **🗺️ Det store billede** (the big picture) shows what you can do when the milestone is done, the latest events and the next tasks – and whether you need to do anything. The chosen planner explains it in plain Danish, and is asked again when something has happened. Above them, a brain and a gear light up while the planner and the worker work, and are dimmed while they rest. |
| 🗑 **Delete a project** | **🗑 Slet** in the project picker removes a stopped project from the list, or also moves its folder to the Recycle Bin. |
| 🏁 **Finished and finish check** | When the planner says the goal is reached, the project shows **🏁 færdigt** instead of stopped, with the planner's reason, and starting it asks first. **🏁 Færdig-tjek** runs the newest finished milestone's last passed test, gathers facts without AI and has one model hold the goal up against them (Claude by default, under ⚙); the verdict is worked out from the facts and the points, so a failed test counts as not finished. A point that is missing can become a wish. |
| 📦 **Archive** | **📦 Arkivér** takes a stopped project off the list; its files, worker scores and learned rules are kept, and it can be brought back at the bottom of the picker. |
| 🔬 **Reverse engineering** | Pick a program (exe, dll, msi, apk, jar, zip, adf …) in the project picker or at the top of the Orchestrator tab and write what you want to know. Pick several files with Ctrl+click (up to 20) to have them analysed together in one project; they must be of the same kind. You can also pick a whole folder: its programs are found for you (up to 8, the main program first), and you can edit the list. The file type picks the tool: 7-Zip unpacks, ILSpy or jadx decompiles, Ghidra analyses machine code. Amiga disks (.adf) work too: their programs are found on the disk and analysed together. You choose the working folder, and each analysis gets its own subfolder in it. You also choose the planner that starts the analysis and the worker that does the tasks: DeepSeek, Claude, NVIDIA or a local model (you pick which local model). You can add your own rules for the worker. Browse works from the phone too, and you can send one or more files from the phone's own storage, one after another, in pieces of 4 MB with a progress bar and Cancel. The programs are only read, never started or installed, and missing tools are fetched with a click. Details in [Reverse Engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering). |
| 🎤 **Speak instead of typing** | Every free text field on the page has a microphone: press it, speak Danish, and press again to stop. It uses the browser's own speech recognition (Chrome, Edge or Safari, over https or localhost), which may send the sound to the browser's maker. |
| 🧰 **Running right now** | **🧰 I gang lige nu** in the footer (in Hjem on the phone) shows the programs the orchestrator has started in the background, grouped per project – e.g. Ghidra, the model test, Craft Anything or the worker itself – with what each is doing (working, waiting, waiting its turn), time, processor and memory use, and its command with keys hidden. It only looks: nothing there can start or stop a program. Updates every 3 seconds; Windows only. |

## Requirements

- **Windows 10/11.** Developed and tested on Windows with PowerShell. Most of it is plain
  Python, but paths and helper scripts assume Windows.
- **Python 3.12+.** Standard library only; no `pip install`.
- **Git** on PATH. The project must be a git repo, or becomes one on `init`.
- **A worker:**
  - DeepSeek Harness (`dsh`) with a `headless` profile (default),
  - Claude Code (`claude`), chosen with `--worker claude` (Opus or Haiku), or
  - Google Antigravity (`agy`), chosen with `--worker antigravity` (Gemini Helium by default).
- **A planner** (at least one):
  - DeepSeek API, with `DEEPSEEK_API_KEY` (default; cheap)
  - NVIDIA NIM, with `NVIDIA_API_KEY` (`--planner nvidia`; Nemotron 3.5 Super by default)
  - Google Gemini, with `GEMINI_API_KEY` (`--planner gemini`; Gemini 3.8 Flash by default). It has a free quota with limits per minute and per day; at the limit per minute the worker waits and goes on
  - OpenCode Go, with `OPENCODE_GO_API_KEY` (`--planner opencode`; `deepseek-v4.1-flash` by default). It is a subscription with limits per 5 hours, week and month; DeepSeek plans when the limit is reached
  - Claude: the Claude Code CLI (subscription) first, otherwise `ANTHROPIC_API_KEY`
  - a local model in Ollama or Strata (`--planner local`; free, but weaker)
- **Optional:**
  - `NVIDIA_API_KEY` if the cloud worker or planner should run on NVIDIA NIM instead of DeepSeek
  - `GEMINI_API_KEY` if they should run on Google Gemini (make the key in [Google AI Studio](https://aistudio.google.com/api-keys))
  - `OPENCODE_GO_API_KEY` if they should run on OpenCode Go
  - the Claude Code CLI (`claude`) if Claude should be the worker (`--worker claude`), review the tests, or take over on escalation
  - the Antigravity CLI (`agy`) if Antigravity should be the worker (`--worker antigravity`) or its models measured in the speed test
  - [Ollama](https://ollama.com) for local worker models and the vision model
  - `opencv-python-headless` (`pip install`) if the worker should be able to see video with the image tool
  - [Strata](https://github.com/Niko1221/Strata) for a faster local worker or planner (see [Strata as local worker](#strata-as-local-worker))
  - Neutrino-2's program and model for a small local worker or planner on Fermion's own server (see [Neutrino as local worker](#neutrino-as-local-worker))
  - [ntfy](https://ntfy.sh) for push notifications
  - [Tailscale](https://tailscale.com) to use the web view away from home (see [Remote access](#remote-access-tailscale))
  - [GitHub CLI](https://cli.github.com) (`gh`, signed in with `gh auth login`) to add a project from one of your own GitHub repositories in the web view
  - Node.js for `kontekst.mjs`

## Installation

```powershell
git clone https://github.com/kackbeam/orchestrator.git
cd orchestrator

# API key for the planner (and the cloud worker)
setx DEEPSEEK_API_KEY "your-key"

# Optional: the shared web page starts automatically at login, and again within a minute if it closes
.\autostart.ps1
```

Open a new terminal after `setx` so the key is available.

### Strata as local worker

[Strata](https://github.com/Niko1221/Strata) is a separate model server that runs Qwen4 35B about twice as fast as Ollama on a
16 GB graphics card. In the model test it solved W4-W6 in 15 minutes with 96-97 points (RTX 4060 Ti, 48 GB RAM). Install Strata,
and let it download the model once (about 37 GB):

```powershell
strata launch --family qwen4-35b-a3b --model balanced --context 128k --vision off --port 8090 --set STRATA_Q4S_PCIE_TIER=0
```

**Strata Qwen4 35B · 128k** is then in the list of local models on ⚙ (as worker and planner) and in the model test as planner and worker. The orchestrator starts Strata when a
task needs it (about a minute the first time, 15 seconds after that) and frees Ollama's models first, because the card has no room for both.
Strata lets go of the card after 10 minutes without use, or as soon as a model in Ollama is needed. While the worker runs on
Strata, local test reviews and tips from a local planner are answered by Strata too. Strata can also be the planner: it then runs with the model's own context (128k), and if the worker has another Strata model on the graphics card, that model answers instead and the log says so. The graphics card holds only one Strata model, so in the planner list a model the worker is using is shown greyed out with the reason, and choosing a Strata worker model other than the planner's switches the planner too.

**Strata Qwen4 35B Compact · 128k** is a second build of Qwen4 35B beside Balanced: about 27 GB instead of 37 GB, so more of it fits on the graphics card, but it is less precise. As a planner it may write a plan of up to 49,152 tokens, thinking included; as a worker its limit is unchanged (32,768). Let Strata fetch it once:

```powershell
strata launch --family qwen4-35b-a3b --model compact --context 128k --vision off --port 8090 --tune skip --set STRATA_Q4S_PCIE_TIER=0
```

It is then in the list of local models on ⚙ (as worker and planner) and in the model test as planner and worker.

**Strata Glimmer 1.5 Abliterated · 128k** is a second model you can add: Muse Glimmer 1.5 30B with the refusals removed. It thinks at the medium level by default, so its answers stay short; a level chosen in the settings still wins. It solved
W4-W6 in 35 minutes with 90-96 points, against 53 minutes in Ollama. Fetch the model and its helper model (14.3 GB), and let Strata
install them with the engine they need (556 MB):

```powershell
$m = "$env:LOCALAPPDATA\Strata\Strata-data\models\glimmer-abliterated"
mkdir $m
curl.exe -L -o "$m\Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf" https://huggingface.co/Kujirachan/Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-GGUF/resolve/main/Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf
curl.exe -L -o "$m\dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf" https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/resolve/main/dflash-Muse-Glimmer-1.5-30B-Q4_K.gguf
strata install --family glimmer --model GSQ-RCO-IQ3_XXS --gguf-dir "$m\Muse-Glimmer-1.5-30B-GSQ-RCO-CHiPS-Abliterated-IQ3_XXS.gguf" --context 131072 --vision none --port 8090 --yes --no-start
```

**Strata Inkling 2 Mini · 128k** writes about 31 tokens a second, and 23 in a long conversation, against 11 in Ollama. Before its drafter was turned on (27 tokens a second) it solved W4 in 5 minutes with 97 points (18 minutes
and 96 points in Ollama), but did not finish the hard W5 within the test's 30 minutes, so W6 was not tested. Let Strata fetch it (about 15 GB):

```powershell
strata install --family inkling-2-mini --model SQ-15 --context 131072 --vision none --port 8090 --yes --no-start
```

It is then in the list of local models on ⚙ (as worker and planner) and in the model test as planner and worker.

**Strata Agents A1 35B · 128k** was no faster than in Ollama before the memory of the conversation was compressed; now it writes about 17 tokens a second in a long conversation instead of 11. Before that it solved W4 in 8 minutes with 91 points (6 minutes and 86 points in Ollama), and
did not finish W5 either. Fetch the file (21.2 GB). The first start also fetches an engine (548 MB), and no other Strata model may be running then:

```powershell
$m = "$env:LOCALAPPDATA\Strata\Strata-data\models\agents-a1"
mkdir $m
curl.exe -L -o "$m\Agents-A1-Q4_K_M.gguf" https://huggingface.co/InternScience/Agents-A1-Q4_K_M-GGUF/resolve/main/Agents-A1-Q4_K_M.gguf
strata install --family qwen36 --model UD-Q4_K_XL --gguf-dir "$m\Agents-A1-Q4_K_M.gguf" --custom-label "Agents A1" --context 131072 --vision none --port 8090 --yes --no-start
```

It is then in the list of local models on ⚙ (as worker and planner) and in the model test as planner and worker.

For a worker, Qwen4 35B is still the best choice of the models: it is the fastest that solves all three tasks.

Strata has one model at a time. When the worker needs another one, the orchestrator starts Strata again with it (about a minute). If Strata is answering another worker right now, it is not thrown out: the switch says Strata is in use with that model. A model is only listed when it is fetched and Strata's setup points at it, so the plain Glimmer is not shown as the abliterated one.

### Neutrino as local worker

[Neutrino-2](https://huggingface.co/FermionResearch/Neutrino-2) is Inkling 2 Mini compressed to 4.8 GB by Fermion Research. It runs only on Fermion's own server, which is partly closed source, and its license is free for personal use (read it before other use).
The whole model fits on the graphics card, with about 9 GB of 16 GB left. In the model test it solved W4-W6 in 14 minutes with 92-97 points at about 98 tokens a second (RTX 4060 Ti), so it is about as good as Qwen4 35B Compact on Strata. It cannot see images.
Fetch the program and the model (about 5.5 GB) into a folder named `neutrino` beside the orchestrator's folder. Run this in the orchestrator's folder:

```powershell
mkdir ..\neutrino
python -m venv ..\neutrino\.venv
..\neutrino\.venv\Scripts\python -m pip install fermion-research==0.3.46 nvidia-cublas-cu12 nvidia-cuda-nvrtc-cu12
curl.exe -L --create-dirs -o ..\neutrino\models\neutrino-2-server.weights https://huggingface.co/FermionResearch/Neutrino-2/resolve/main/neutrino-2-server.weights
curl.exe -L -o ..\neutrino\models\neutrino-2-draft-server.weights https://huggingface.co/FermionResearch/Neutrino-2-Draft/resolve/main/neutrino-2-draft-server.weights
```

**Neutrino 2 · 128k** is then in the list of local models on ⚙ (as worker and planner) and in the model test. The orchestrator starts the server when a task needs it and stops it after 10 minutes without use. It takes turns with Strata and Ollama on the
graphics card by the same rules as above. A Neutrino server you started yourself is neither used nor stopped. As planner it is asked to follow the plan's form, but unlike Strata the server does not enforce it.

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
python orchestrator.py run    <project> [--planner deepseek|nvidia|gemini|opencode|claude|local] [--worker dsh|claude|antigravity] [--no-cloud | --cloud-only]
python orchestrator.py status <project>
python orchestrator.py pause  <project>
python orchestrator.py svar   <project> <text>
python orchestrator.py ønske <project> <text>
python orchestrator.py tip    <project> [--planner deepseek|nvidia|gemini|opencode|claude|local]
python orchestrator.py live   <project>
python orchestrator.py web    [<project>] [--port N] [--wait] [--stop] [--restart]
python orchestrator.py notify

python bench.py planner --kind deepseek|claude|nvidia|gemini|opencode|local [--model M] [--cases quick|full]
python bench.py worker  --kind cloud|nvidia|gemini|opencode|local [--model M] [--cases quick|full|easy|both]
```

| Command | Does |
|---|---|
| `init` | Creates `.orch/` with the goal. `--offset N` if N milestones were already done without the orchestrator. |
| `run` | Plans, executes, tests and commits until you stop it or it asks you something. |
| `status` | Shows milestone, tasks and status. |
| `pause` | Stops after the task that is running now. |
| `svar` ("answer") | Answers a pending question from another window. |
| `ønske` ("wish") | Ask for a new feature; the planner takes it into the next milestone. Without text it shows the list of wishes. |
| `tip` | Asks the planner for one tip about the project; the answer shows in the **📝 Tip** sheet on the web view. |
| `live` | Shows the model's text and thinking in the terminal as it writes. |
| `web` | Starts the web view. Without a project: the shared page for all projects. It starts again by itself if it closes; `--stop` keeps it stopped until you start it yourself, and `--restart` starts it again without touching the projects that run. |
| `notify` | Sets up and tests push notifications. |
| `bench.py` | Model test of a planner or worker model; the results show under ⚙ in the web view. |

## The web view

`run` starts a web page on port 8765 by itself. There is also a shared page that is always
running and shows all projects; if it closes, it starts again within a minute (`autostart.ps1`
sets up the watchdog), and `web --stop` keeps it stopped until you start it yourself. The interface is in Danish.
On a phone the page has a dashboard of its own: the tabs sit at the bottom (Hjem, Plan, Arbejde, Crew, Mere), and Hjem gathers the status, three gauges, the milestone, the crew, the buttons and the latest news. On every screen except a phone the tabs are a menu on the left (Hjem, Log, Live, Plan, Crew, Mere), and Mere gathers Reviews, Worker-regler, Orchestrator, Dokumentation, System og forbrug, Indstillinger and Modeller og test.

- **Model status (top card):** the worker's latest tool call – the file and ± lines, or the
  command – with the same chip and colours as in Live, across phases while there is a tool
  call in the current turn; otherwise what it is doing in plain words ("Retter kode" – fixing
  code, "Kører tests" – running tests, "Venter på et baggrundsjob" – waiting on a background
  job …). With a small playful word next to it, time, context use and milestone progress. When the worker waits on a tool with a time limit, a bar fills up with a clock,
  e.g. ⏳ 3:12 / 10:00. While a test runs outside the sandbox, the top of the status card
  shows **🧪 Tester** (testing) with a clock, e.g. 🧪 Tester · ⏱ 3:12; the test's name is on
  hover. When the test is done,
  ✔ Test bestod or ✘ Test fejlede (test passed / failed) is shown there for 15 seconds. At the
  top, next to the project name, two small pills show the planner and the worker on the current
  task, e.g. 🧠 Planner DeepSeek → 🛠 Worker Qwen4 35B; when the project is stopped, they show the saved
  choices for the next start. A countdown in the middle of the bar shows how long the worker's attempt may
  still take, e.g. ⏳ 113:42 (⏸ while a test review runs, as the clock stands still; ×2 on the
  second attempt and so on). It starts over at each attempt, turns amber under 20 minutes and
  red under 5 minutes, and a tap says how much time is left. On the phone the pills sit under
  **Mere**. Tap a pill to switch planner or worker; the choice is saved at once and used
  from the next attempt or task, or at the next start when the project is stopped. Choosing a local
  worker model keeps the cloud reviews when the planner is in the cloud, and the menu says
  whether they follow; with a local planner too, the choice means that everything stays on
  the PC. A ♥ on a model makes it a favourite: favourites stand first in every
  list where a model is chosen (planner, worker, cloud, reviewers, the lists under ⚙ and a
  new analysis project); they are saved on the PC and shared by all projects. The list shows each
  model's context window and speed from the latest speed test, for each model a 💭 badge
  with the thinking levels it allows, and for the worker its average
  score across all projects with the number of milestones (⭐ 7,5 (4)). In the cloud model lists the two OpenCode Go models that use least of the subscription per call are marked **billigst** (cheapest) and the two that use most **dyrest** (most expensive), and DeepSeek's own models are marked **koster kredit** (costs credit); hover a mark to see the price per million tokens in and out and how many calls the subscription lasts for. The worker pill also shows
  the worker's speed on its last model call, e.g. ⚡ 42 tok/s – with ≈ in front when it is
  approximate or comes from the speed test. If you choose another worker or model while a run
  is going, a ⏳ badge below the pill shows the chosen one until the run uses it from the next
  attempt or task. Next to the pills is a **☁ Kun sky** (cloud only)
  switch, when Claude is not the worker: it sends every task to the cloud, or back to the
  local model, and the choice is used from the next attempt or task. With Antigravity as the
  worker a leftover cloud-only setting is ignored, as with Claude. On the
  right of the card are six rings that fill like a gauge: the filled part runs green →
  yellow → red along the ring. That goes for the worker's and the planner's context (faded out when there is
  none), the graphics card's load, its memory (VRAM), system RAM and the graphics
  card's temperature (the ring is full at 100 °C). On the phone three rings show: the
  worker's context (**WORKER**), the planner's context in its latest call (**PLANNER**,
  saved in `.orch/logs/planner-context.json` for every planner; reviews do not count) and
  **VRAM**. RAM, load and temperature are hidden on the phone. Hover a ring to see the context's tokens and tok/s, the card's name, VRAM,
  temperature and watts, or RAM used – including how many GB of the model that could not fit
  in VRAM.
- **☀️ Hold skærmen tændt (keep the screen on):** a switch under Mere that keeps the screen on while the page is open (needs https via Tailscale).
- **❔ Hvad betyder ikonerne? (what do the icons mean)** under Mere explains every sign in the log.
- **Log:** everything the console shows, one card per task, with the filters All, Important and
  Errors (with the number of warnings and errors). Tool calls have coloured chips (read, edit,
  run), and the context % only shows when it changes. ⇕ folds all tasks, and a click on a long
  command shows all of it. The same tool call or remark the worker repeats is collected into
  one row with a counter, e.g. ×3; repeated waiting on a background job (`job_output`,
  `wait_agent`) is collected too.
- **Live:** the model's thoughts and actions as it writes. Tool calls have coloured chips, and
  a JSON answer (e.g. a review or a plan) is shown as quiet code with the field names
  highlighted. On the phone 📋 To-do and 💭 Overvejelser are chosen in the bar under Arbejde,
  and Live shows 🛠 Handlinger only; in a narrow window To-do is in the left menu. Each thinking round is a card that folds; folded, its header shows the start
  of the first thought. Each action card's header stays at the top and shows the round's newest tool
  call, so it is seen without scrolling.
- **Plan:** a tree of milestones and tasks on the left and a large info window on the right.
  Choose a milestone to read in plain words how it went, why it was made, what each task gave,
  and the time, attempts and price; choose a task for its goal, result and technical details.
  While the planner is planning, its output is shown live at the top of the info window.
  On the current milestone, **↺ Start forfra**
  (start over) runs all its tasks again, either with the files rolled back to how they were before
  the milestone (a new git commit; uncommitted changes are stashed) or kept as they are.
  On an older milestone, **⏪ Rul tilbage hertil** (roll back to here) takes the project back to before
  it. The milestones after it leave the plan, and the chosen one runs again or is planned anew. The old
  work stays in git, and a copy of the plan is kept in `.orch/logs/`. A task that has not begun can be
  removed with **🗑 Slet opgave** (delete task). The goal card has **✏️ Ret eller tilføj** (edit
  or add) to change the goal while the project is stopped; the change applies from the next
  milestone planned. On a milestone with a passed test, the **🧪 Milepælens test** card runs its
  last passed test or all its passed tests again, outside the sandbox, and shows the output
  and the files the test changed without committing; it can be stopped. A run started
  meanwhile waits for the test. See
  [Web View](https://github.com/kackbeam/orchestrator/wiki/Web-View#plan).
- **Worker-regler:** everything the worker is told in every task, on its own tab. Suggested rules stand at the top in their own section (add, edit, reject), and each says the rule is added to what the model already has and replaces nothing. Below are the learned rules folded per model (the model in use is unfolded first, and each model shows how many of the 8 places are taken), your own rules for the project with a switch each (an off rule stays saved, but the worker does not see it; in the settings it is a line that starts with # or //), which you can add, edit and delete, and the worker's fixed rules in a fold. The yellow number on Mere leads straight to the page.
- **Orchestrator:** the image and video model for all projects (**👁 Billeder og video**), the worker timeout, daily DeepSeek budget, milestone, test and report review on/off, max ☁ tasks per milestone, the cloud worker (on / reviews only / off / cloud only; with **Kun til reviews** every task runs on the local model and cloud models still review), the worker thinking level, when Claude takes over as worker after failed attempts, a cloud model pool the orchestrator picks from per cloud task, and the prompt each worker attempt got.
- **Dokumentation:** a file tree of the project's and the orchestrator's Markdown documentation and wiki copies, with a reader for each file (see [Web View](https://github.com/kackbeam/orchestrator/wiki/Web-View#dokumentation)).
- **👾 Crew:** profiles for the three characters – BitCruncher, J-Rod and Boo – with level, title, their own numbers and badges shared across all projects. They play the worker's subagents when it sends some out: while a subagent works, its character stands in the bottom bar. Only for fun and uses no tokens: nothing changes what the run does or what a subagent is told (see [Web View](https://github.com/kackbeam/orchestrator/wiki/Web-View#crew)). With the dsh worker the tab also has switches for the scout before big tasks and for the worker's own subagents (off, the worker gets no subagent tools).
- **⚙ Settings:** cloud worker, planner (DeepSeek, Claude, NVIDIA, Gemini, OpenCode Go or local), Claude model for the planner, worker (dsh, Claude with Opus or Haiku, or Antigravity), models, the planner and worker thinking levels, reviews, the worker score, timeouts and daily budget. The planner and
  the worker can also be chosen with the two pills at the top, also when the project is stopped, and with the
  three buttons at the top of ⚙ (planner, worker and cloud), which open the same picker; unsaved
  changes in the form stay. The presets (Kun lokalt, Standard, Maks kvalitet) set the planner too; Maks kvalitet also sets the planner and worker thinking to max. Under **Mere** in the left menu, **System og forbrug**, **Indstillinger** and **Modeller og test** open each part. Changes take
  effect from the next attempt or task. The **🧪 Model test** and **⚡ Speed test** live here too (see below).
  Under **⚡ Hvor hurtig er modellen nu?**, **⚡ Test nu** measures one chosen model right now (3 runs, tokens per second), says whether it is faster or slower than usual and shows the result per day.
  Under ⚙ Kørsel are the **🧭 Stående instrukser** (standing instructions): fixed rules for the
  planner (e.g. "commit after every milestone") that the milestone review must respect too.
  Under ⚙ → Kontrol each reviewer job can be given a model of its own with the same picker as
  the lines in the header: milestone review, failed-test review (also for a worker going in
  circles), worker score, the guard's judge and who holds the goal up against the project in
  the 🏁 Færdig-tjek; the DeepSeek model for the test review can be chosen too. These choices
  are saved at once. With an OpenCode Go key, ⚙ → System shows how
  much of the Go subscription's 5-hour, weekly and monthly limits is used.
- **Questions:** buttons for approval, a field for corrections and **🧭 Spørg planlæggeren, hvad du skal svare** (ask the planner what to answer), which explains the question and marks the answer it recommends. You still answer yourself.
- **Project picker:** switch between projects, and start or pause them. When you
  start one while another runs, you can pause the other first; a project can also be queued. Only one
  project runs at a time, also when you start it from a terminal: while another project runs, **▶ Start** is locked as **🔒 <name> kører**. When another project than the one shown is running or waiting
  for an answer, a bar above the tabs says so, and one tap switches to it. A project the planner calls finished shows **🏁 færdigt**, and starting it asks first; **🏁 Færdig-tjek** checks it against the goal, and **📦 Arkivér** takes a stopped project off the list (see [Web View](https://github.com/kackbeam/orchestrator/wiki/Web-View#several-projects)). **➕ Tilføj projekt** in the picker adds a project from a folder on the PC or downloads one of your own GitHub repositories; see [Web View](https://github.com/kackbeam/orchestrator/wiki/Web-View#several-projects). The **🔬 Reverse engineer et program** button in the picker
  turns a program file into an analysis project (see [Reverse Engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering)).
  The same sheet opens from the **🔬 Reverse engineering** card at the top of the Orchestrator tab.
- **▶ Start:** when the project shown is stopped, **⏸ Pause** at the bottom becomes **▶ Start**.
  While another project runs, it is locked and shows **🔒 <name> kører** instead; stop that project first, or put this one in the queue.
  On the phone the buttons are in Hjem, and Pause is called **⏹ Stop**, also in the project picker, where the badge **⏹ stop efter opgaven** (stop after the task) and **▶ Fortryd stop** (undo stop) use the same word; it does the same. The computer still says Pause.
- **⛔ Nødstop** (emergency stop): stops the run at once (tap twice) without finishing the
  current task. The second tap must come 1–5 seconds after the first, and the button turns
  red while it waits for it. **⏸ Pause** finishes the task first. The web page checks that the
  process in `.orch/RUN.json` is still the orchestrator that wrote the file (its start time),
  so a pid Windows gave to another program after a run is neither shown as running nor
  killed. `RUN.json` is removed when the run ends. If the run cannot be stopped, `RUN.json` is
  kept and the page says that the run is still going. A run also holds an operating-system
  lock while its process lives, so it still counts as running when `RUN.json` is lost; the
  lock is released when the process ends, however it ends.
- **The crew in the footer:** while the worker has subagents out, three characters – BitCruncher, J-Rod and Boo – stand in the bottom bar on the computer and in **Hjem** on the phone and play those, one for each subagent. Each
  says what it is doing, and a tap opens its profile on the **👾 Crew** tab. They disappear when
  the attempt ends, and when the run waits for an answer or has stopped. In the log, every row of a subagent carries the same character's name,
  and the first and last row also say `agent · <name>`.

The page follows along while the model works, and reloads itself when `webview.py` changes.
The phone has a dashboard of its own, and every other screen has the computer's. On Hjem it
shows it all on one screen: the status and gauges, the milestone, the latest news, a brain and
a gear that show whether the planner and the worker are working right now, **📍 Lige nu** and
**🗺️ Det store billede**, explained in plain Danish by the planner, and whether you need to do
anything. Who reviews the work, and with which model, stands in the top bar on every tab. Drag the small bars between the windows on Hjem, Live and
Log to change their size, and the bars under the windows on Hjem to change their height; a
double click gives the standard size back, and **Mere → Nulstil vinduernes størrelse** resets
them all. Each browser remembers its own sizes. In a narrow window the menu becomes a strip
of icons.

![Plan on a computer](docs/screenshots/desktop-plan.png)

| Home (Hjem) | Plan | Live | Settings |
|---|---|---|---|
| ![Home](docs/screenshots/phone-home.png) | ![Plan](docs/screenshots/phone-plan.png) | ![Live](docs/screenshots/phone-live.png) | ![Settings](docs/screenshots/phone-settings.png) |

**Live** shows the model's thoughts, its actions (read, edit, run) and a to-do list. On a
computer they are three panes side by side. On the phone, under Arbejde, Live shows
🛠 Handlinger alone, while 📋 To-do and 💭 Overvejelser have their own tabs in the bar.

![Live view on a computer](docs/screenshots/desktop-live.png)

**Log** shows each task as a card with status, attempts, number of tool calls and time.

![Log on a computer](docs/screenshots/desktop-log.png)

### Model test

Under ⚙ there is a **🧪 Modeltest** card. Pick 🧠 Planner or 🛠 Worker and a model (each
model in the list is tagged *planlægger* – planner – or *worker*), and press
**Hurtig test** (quick: one task) or **Fuld test** (full). A worker also has **Fuld test,
begge sæt** (full, both sets). Every model gets exactly the same tasks:

- **Planner:** plans the first milestone for three made-up projects with the orchestrator's own
  prompt. Score = 40 % automatic checks (fields, test, files, size, coverage) + 60 % a DeepSeek
  judge rating coverage, task size, self-containedness, testability and order.
- **Worker:** solves three coding tasks in a temporary git project, in the sandbox and with
  the test bridge (W4 bugs across modules, W5 template engine, W6 log statistics). Score =
  visible test (25 on the 1st attempt, 12 on the 2nd), hidden tests the worker can't see (up
  to 45), code quality judged by DeepSeek (15), only the necessary files changed (5), few
  tool calls (5) and a clean change for the cheat guard (5). **Fuld test, begge
  sæt** (both sets) runs the easy tasks (W1–W3, called v1) first and then W4–W6. The two sets show separately.

The **🏆 leaderboard** shows score, time (the worker's own time), wait for the first answer,
tokens/s and cost, and you can sort it by score,
tokens per second or time per task. For the worker test a dropdown picks the task set,
**Testsæt v2 (W4–W6)** or **Testsæt v1 (W1–W3, lette)**. It has two
columns – local models on the left and cloud models on the right – with 6 per column and a
**Vis flere** (show more) button if there are more. On the phone only one column shows at a
time, picked in a dropdown (local or cloud models). Tap a model for the judge's reasoning and
the plan itself. Tap 🗑 twice on a single test result to delete
it. Hover the badges on a test result for a short explanation (visible and hidden test,
guard, time, tok/s, cost and score). A local test waits while a project is using the GPU, and tries for up to 3 minutes to get it; if the model still cannot start, its result shows as not measured. Under **☑ Sæt flere i kø** (put
several in the queue) you can queue several models and choose the test: quick, full
(W4–W6), the easy set alone (W1–W3) or both sets (W1–W6). They are tested one after another,
and a task that goes over the time limit (1–60 min per task) is stopped, while the model's
other tasks still run – they go first in the queue, each with its own time limit; waiting
for the graphics card does not count in the time limit. That result is saved as stopped and
does not count in the average. The same model and the same tasks are not queued
twice; a test that covers the tasks the same model already waits for takes over its place. Tap ↻ on a
model to queue a full test of the set shown again; its card shows if the test is running,
waiting for the graphics card or which place it has in the queue. Tap a task's points twice
(e.g. W2 100) to queue only that task again.
The same runs from the command line with `bench.py` (see Commands), also with one task's id,
e.g. `--cases W2`.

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
- **Cheat guard before commit.** The orchestrator stops if:
  - a test file was changed without being listed in the task's files (also `*.test.*`,
    `*.spec.*`, `__tests__/`, `*_test.go`, `*Test.cs` and the like), or a test file is
    deleted or renamed away – also one the task lists, which the judge may approve
  - a test is turned off or checks nothing, or a test script loses all its checks, e.g.
    `pytest.skip`, `xit`, `@Disabled`, `t.Skip()` or `assert True` (a conditional skip such
    as `skipif` is ordinary)
  - new lines look like temporary diagnostics, mocks or fakes, e.g. `use_mock`,
    `temporary debug` or `tmp_debug`

  A judge reads every flagged change: the model chosen for the guard, else the planner, or
  Claude when the planner is local. If it
  is sure, the change is committed or sent back to the worker without waiting for you. You
  are asked in doubt, on a stop verdict, when a send-back has no message to the worker, when
  the judge would commit a change where a test not in the task's files is deleted or a test is
  turned off, or a change too large for it to see all of it, and when it would send the task
  back after the guard itself has done
  so twice. A local judge can only recommend. You can commit anyway, send the change back,
  stop, or have the judge analyse it. The decision is in the log and in the task's details.
  Turn it off under ⚙ → Kontrol (`ORCH_GUARD_AUTO=0`). The guard only looks at what is
  committed now (staged vs HEAD), so commits made outside the orchestrator while the task ran
  are named in the log and not stopped. Commits the worker makes itself, although it is told
  not to, are recognised from its log and checked like its other work.
- **Test review** as soon as the worker's test passes. Important findings about the program go to
  the worker in the same session; a finding that is still not solved after the worker's fix goes back
  once more, and new findings then wait for the milestone review. Findings about how documentation is
  tested are only noted. The test and failure reviews are told the user's messages to the worker.
  DeepSeek does it by default; Claude, NVIDIA, Gemini or a local model can be chosen under ⚙ → Kontrol
  (Claude runs on your subscription, and DeepSeek takes over when it does not answer). Claude as
  the worker runs the test itself, so its tests are reviewed when it is done.
- **Report review** in reverse engineering projects where it is on. The report and the methods it
  names go to the reviewer, which checks that the conclusions match the code. It only works when
  the program has source code (e.g. C# and Java), not with machine code; the run says at start
  when it is skipped. Important findings go to the worker once, in the same session. Off by
  default; on in new reverse engineering projects that may use the cloud (`ORCH_REVIEW_REPORTS`).
- **Craft Anything for the worker.** When [Craft Anything](https://github.com/storytold/craft-anything) is
  installed, the worker (dsh or Claude) can get 13 of its tools for reading finished programs.
  `craft_proxy.py` only passes those tools through, and only for files in the project folder. They add about
  4,300 tokens to every model call. Off by default; on in new reverse engineering projects, except Amiga programs, which it cannot read. Switch it under
  ⚙ → Kontrol → Craft Anything til workeren (`ORCH_CRAFT_ANYTHING`).
- **Milestone review** with a cloud model. The milestone review does not blame the milestone for commits you
  made yourself meanwhile.
- **Sandbox.** The dsh worker runs in a sandbox. Claude Code and Antigravity workers run
  without the sandbox and run the task's test themselves. The test bridge only runs the test
  command the planner wrote. The scripts that command starts may be written by the worker, and they
  run outside the sandbox with your user's rights.
- **It doesn't stop your programs.** A shell command that stops programs by name
  (`Stop-Process -Name`, `taskkill /IM`, `pkill`, `killall` …) never reaches the worker's
  harness: the live proxy replaces it with a message that the command was blocked, and the log
  says 🛡 blokeret. The worker is told to stop only programs it started itself, by process id;
  with Claude Code as the worker those by-name commands are disallowed.
- **API keys are not passed to tests** or to Claude or Antigravity as the worker, so they don't end up in a log by
  accident. This does not stop hostile code: the keys are still in your Windows user environment.
- **Secrets stay out of git:** `web-token.txt`, `notify.txt`, `projects.json` and everything
  under `.orch/logs/`.
- **🔎 Find årsagen only reads.** Claude gets the tools Read, Glob and Grep, no commands, no
  writing and no web, and only files in the project folder; files that usually hold secrets
  (`.env*`, keys, credentials, tokens and SSH keys) are disallowed. Text in files and logs is
  data, not instructions.
- **Cloud means sharing.** In cloud tasks, the project's code is sent to the cloud worker
  (DeepSeek, NVIDIA NIM, Google Gemini or OpenCode Go); the planner uses one of the same
  providers, and reviews use DeepSeek by default (the test and report review, the milestone
  review, the failure review, the worker score and the guard's judge can each use another
  chosen model: Claude, NVIDIA, Gemini, OpenCode Go or a local one). On Gemini's free
  quota Google may use the content to improve its products. A change the cheat
  guard flags is read by its judge too: the chosen guard model, else the planner, or Claude
  when the planner is local. With ☁ Sky chosen for a local worker's subagents, the files they read are sent to the cloud too. Use
  `--no-cloud` if the code must not leave the machine, and turn the guard's auto-judgement
  off under ⚙ → Kontrol (`ORCH_GUARD_AUTO=0`) when the planner is local. A
  [reverse engineering](https://github.com/kackbeam/orchestrator/wiki/Reverse-Engineering)
  project sends the decompiled code to the cloud too unless **Brug kun den lokale model** is
  ticked when it is made; it also makes the cheat guard ask you every time.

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
    ├── QUESTION.json    # question waiting for an answer (not in git)
    ├── WISHES.json      # feature wishes from you (not in git)
    ├── USER_NOTE.txt    # standing instructions for the planner (not in git)
    ├── INFO.json        # the info panels' explanation (not in git)
    ├── NOTICES.json     # important messages shown in the web view
    ├── FINISHED.json    # the planner's word that the goal is reached (not in git)
    ├── FINISH_CHECK.json # the newest 🏁 Færdig-tjek (not in git)
    ├── rolled-back/     # ignored reports in findings/ from given-up tasks (not in git)
    └── logs/            # prompts, replies, tests, reviews, costs (not in git)
```

## Settings

The full list is in [BRUG.md](BRUG.md#indstillinger-miljøvariabler) (Danish). The most
important:

| Variable | Default | Meaning |
|---|---|---|
| `DEEPSEEK_API_KEY` | | Key for DeepSeek (planner, review and the cloud worker on DeepSeek) |
| `NVIDIA_API_KEY` | | Key for NVIDIA NIM (the cloud worker and `--planner nvidia`) |
| `GEMINI_API_KEY` | | Key for Google Gemini (the cloud worker and `--planner gemini`) |
| `OPENCODE_GO_API_KEY` | | Key for OpenCode Go (the cloud worker, `--planner opencode` and the test review) |
| `ANTHROPIC_API_KEY` | | Key for `--planner claude` and Claude analysis |
| `ORCH_DEEPSEEK_MODEL` | `deepseek-flash` | The planner's model |
| `ORCH_NVIDIA_PLANNER_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | The planner's model with `--planner nvidia` |
| `ORCH_GEMINI_PLANNER_MODEL` | `gemini-3.8-flash` | The planner's model with `--planner gemini` |
| `ORCH_OPENCODE_PLANNER_MODEL` | `deepseek-v4.1-flash` | The planner's model with `--planner opencode` |
| `ORCH_CLAUDE_MODEL` | | The planner's model with `--planner claude`, for Claude analysis and for the Claude worker on escalation (worker = dsh): `opus`, `sonnet` or `haiku`. Empty = Claude Code's own default |
| `ORCH_CLAUDE_WORKER_MODEL` | `opus` | The Claude Code model when `--worker claude`: `opus` or `haiku` |
| `ORCH_AGY_MODEL` | `Gemini Helium (Medium)` | The model when `--worker antigravity`: chosen in the worker picker (Gemini Helium, Neon, Carbon or Hydrogen) |
| `ORCH_CLAUDE_ESCALATE_AFTER` | 3 | After this many failed attempts at one task, the next attempt runs on Claude Code (only with worker = dsh and if `claude` is installed). `0` = never |
| `ORCH_CLOUD_PROVIDER` | `deepseek` | The cloud worker's API: `deepseek`, `nvidia` (NVIDIA NIM), `gemini` (Google Gemini) or `opencode` (OpenCode Go) |
| `ORCH_NO_FALLBACK` | | `1`: the cloud worker does not switch from NVIDIA, Gemini or OpenCode Go to DeepSeek when they are down (or the Go limit is reached), an OpenCode Go planner does not fall back to DeepSeek, and a task stays on a cloud model that is too slow |
| `ORCH_SLOW_WAIT_S` | 60 | A cloud model that waits at least this many seconds before its first output, four calls in a row, is too slow: the task moves to another model, and the attempt does not count. This can also be local Strata with cloud only. `0` = never |
| `ORCH_STALL_S` | 300 | A cloud call that has given nothing new for this many seconds is stopped and asked again by the live proxy; twice in a row, the task moves to another model. An NVIDIA or OpenCode Go review that gives nothing new for this long is given up, and DeepSeek takes it over. `0` = never |
| `ORCH_CLOUD_MODEL` | `deepseek-flash` | The cloud worker's model (on NVIDIA: `nvidia/nemotron-3.5-super-vl-120b-a12b`, on Gemini: `gemini-3.8-flash`, on OpenCode Go: `deepseek-v4.1-flash`) |
| `ORCH_CLOUD_ONLY` | | `1`: all tasks in the cloud |
| `ORCH_CLOUD_MAX` | 4 | ☁ tasks per milestone |
| `ORCH_WORKER_EFFORT` | | How much the worker thinks: `off`, `low`, `medium`, `high`, `max` (⚙ → Worker-tænkning). Works with local models (Ollama, Strata), Claude and the cloud models. A model without the level uses its nearest one. A lower level does not apply to hard tasks handed on to the cloud or Claude. Empty = the model's own default. The old name `ORCH_CLOUD_EFFORT` still works |
| `ORCH_PLANNER_EFFORT` | | How much the planner thinks when it plans a milestone: `off`, `low`, `medium`, `high`, `max` (⚙ → Planlægger-tænkning). Works with DeepSeek, Claude, NVIDIA, Gemini, OpenCode Go and local models. A model without the level uses its nearest one, and if the provider refuses it, planning uses the model's own default; the 💭 badge in the model list shows what each model can be set to. Empty = the model's own default |
| `ORCH_WORKER_TIMEOUT_MIN` | 150 | Max minutes per worker attempt. A dsh worker that is writing when the time is up gets a third more, at least 10 minutes, once per attempt |
| `ORCH_LOOP_ABORT` | 8 | Stops the worker when it calls the same tool with the same arguments that many times in a row, or goes round in the same two to four calls for that many rounds. A tip from the guard first gets a few calls to work; twice the limit always stops, and repeated waiting on a background job (`job_output`, `wait_agent`) stops only at five times the limit, and only when the same wait has also lasted at least 30 minutes. `0` = never |
| `ORCH_LOOP_REVIEWS` | 2 | Reviews when the worker goes in circles, per attempt (the failure reviewer, DeepSeek by default) |
| `ORCH_REVIEW_TESTS` | 1 | `0` turns test review off |
| `ORCH_SCOUT` | off | `1` turns it on; the orchestrator then sends out a helper of its own before a big task. It has a switch under ⚙ and on the Crew tab (only with the dsh worker). Only when the worker's model is in the cloud; a report already made is still used |
| `ORCH_SCOUT_MIN_KB` | 50 | How many KB of text the task's files must hold before the helper is sent out |
| `ORCH_SUBAGENTS` | on | `0` turns the worker's own subagents off: it then gets no subagent tools and no rule about them; `cloud` makes a local worker's subagents run on the chosen cloud worker model (☁ Sky), up to three at once, with the files they read sent to the cloud; they fall back to the worker's own model when the cloud is off or does not answer. It has a choice under ⚙ and on the Crew tab (only with the dsh worker): same model, ☁ Sky or off. The scout has its own switch |
| `ORCH_AUTO_CAUSE` | 1 | `0` turns off that Claude looks for the cause by itself after three runs in a row with the same part of the test failing. It also has a switch on the Crew tab |
| `ORCH_REVIEW_REPORTS` | 0 | `1` turns on review of the analysis reports in reverse engineering projects (on in new reverse engineering projects that may use the cloud) |
| `ORCH_CRAFT_ANYTHING` | 0 | `1` gives the worker Craft Anything's reading tools for programs (on in new reverse engineering projects, not for Amiga programs) |
| `ORCH_TEST_REVIEWER` | `deepseek` | Who reviews the tests and reports: `deepseek`, `claude`, `nvidia`, `gemini`, `opencode` or `local` (Claude uses your subscription and falls back to DeepSeek when it does not answer; local also works with `--no-cloud`) |
| `ORCH_TEST_REVIEW_DEEPSEEK_MODEL` | | The DeepSeek model when DeepSeek reviews the tests; empty = the same as the planner's DeepSeek model |
| `ORCH_TEST_REVIEW_NVIDIA_MODEL` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | The model when NVIDIA reviews the tests |
| `ORCH_TEST_REVIEW_GEMINI_MODEL` | `gemini-3.8-flash` | The model when Gemini reviews the tests |
| `ORCH_TEST_REVIEW_OPENCODE_MODEL` | `deepseek-v4.1-flash` | The model when OpenCode Go reviews the tests |
| `ORCH_TEST_REVIEW_LOCAL_MODEL` | `qwen4-35b-64k:latest` | The Ollama model when a local model reviews the tests |
| `ORCH_TEST_REVIEW_CLAUDE_MODEL` | `sonnet` | The Claude model when Claude reviews the tests: `opus`, `sonnet` or `haiku` |
| `ORCH_STRATA_PORT` | `8090` | The port Strata answers on |
| `ORCH_NEUTRINO_PORT` | `8100` | The port Neutrino answers on |
| `ORCH_NEUTRINO_DIR` | `..\neutrino` | The folder with Neutrino's program (`.venv`) and model (`models`) |
| `ORCH_TEST_KEYS` | | Names of API keys the project's tests may have anyway, separated by commas |
| `ORCH_REVIEW_MILESTONE` | 1 | `0` turns milestone review off |
| `ORCH_MILESTONE_REVIEWER` | | Who reviews a finished milestone: `provider` or `provider:model` (e.g. `claude:opus`, `gemini:model`, `local:model`). Empty = DeepSeek. A chosen cloud model is not used with `--no-cloud`; a local model works there |
| `ORCH_FAIL_REVIEWER` | | Who reviews a failed test and a worker going in circles: `provider`, `provider:model` or `off`. Empty = DeepSeek. Not a local model; a chosen cloud model is not used with `--no-cloud` |
| `ORCH_DOC_GATE` | 1 | `0` turns off re-running the milestone's gate after the documentation step |
| `ORCH_EARLIER_TESTS` | 1 | `0` turns off running the milestone's earlier tests after each task's own test |
| `ORCH_WORKER_SCORE` | `claude` | Who grades the worker model after each milestone: `claude`, `deepseek`, `0` (off), or `provider` / `provider:model` (e.g. `claude:opus`, `local:qwen4-35b-64k`). With `--no-cloud` only a local model or Claude is used |
| `ORCH_WORKER_LESSONS` | | `0` turns learned rules off: no suggestions, and approved rules are not added in this project |
| `ORCH_GUARD_AUTO` | on | `0` turns off the cheat guard settling clear cases itself; it then asks you every time |
| `ORCH_GUARD_JUDGE` | | Who judges a flagged change: `provider` or `provider:model`. Empty = the planner (Claude when the planner is local). A local model only gives a recommendation, and with `--no-cloud` only a local model or Claude is used |
| `ORCH_FINISH_JUDGE` | `claude:opus` | Who holds the goal up against the project in the 🏁 Færdig-tjek: `provider` or `provider:model` (e.g. `claude:opus`, `gemini:model`, `local:model`) or `off`; also chosen under ⚙ → Hvem laver færdig-tjekket. With `--no-cloud` only a local model or Claude is used, and a project that keeps everything local is only judged by a local model |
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
The cost is shown after every call and logged in `.orch/logs/cloud-usage.jsonl`. With NVIDIA
NIM as the cloud worker the log says gratis (free), with OpenCode Go på Go-abonnementet (on
the Go subscription; the calls count against its 5-hour, weekly and monthly limits), and with
Gemini pris ukendt (price unknown); the running total in the log is DeepSeek's alone. If
billing is set up for the Gemini key's project, Google charges for the calls; see the usage
page in Google AI Studio.

## Limitations

- Built for and tested on Windows.
- The worker must be DeepSeek Harness, Claude Code or Google Antigravity. Other agents need an adaptation in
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
| `report_review.py` | Review of the analysis reports in reverse engineering projects: compares the conclusions with the methods they name. |
| `craft_proxy.py` | Filter between the worker and Craft Anything: only reading tools, only files in the project folder. |
| `scout.py` | The helper the orchestrator sends out before a big task: when it is used, what it is asked, and its time limit. |
| `crew.py` | The three characters – BitCruncher, J-Rod and Boo – that play the worker's subagents, with their profiles, levels, titles and badges, and their shared numbers in `crew.json` (not in git). Only for fun. |
| `image_looks.py` | The pictures the vision model has looked at: a copy with the question and the answer in `.orch/logs/vision` (the newest 200 per project), shown from the 👁 line in the log. |
| `attempt_notes.py` | The handover to a task's next attempt: what the previous attempt changed, read, ran and wrote, read from its log. |
| `worker_check.py` | The planner's check of the worker while a task runs: the worker's latest steps, the changes, the test output and the verdict (on track, stuck, going round in circles or off course). |
| `find_cause.py` | **🔎 Find årsagen**: Claude reads the project's files, screenshots and the task's test runs with read-only tools and says why the test fails, with evidence and a message to the worker. |
| `amiga.py` | Amiga disks and programs for reverse engineering: reads files from an .adf disk image and rewrites Amiga programs as ELF for Ghidra. |
| `webview.py` | The web view (one Python module with HTML, CSS and JS built in). |
| `jobs.py` | **🧰 I gang lige nu**: the programs the orchestrator has started in the background, per project, for the web page's sheet. It reads the process trees on Windows (from the web page and from runs started in a terminal too) and hides keys in the command; it cannot start or stop anything. |
| `infopanel.py` | The two info panels on a computer: reads status, attempts, the next tasks and whether the user must act from the project's files; the planner writes the explanation in plain Danish. |
| `milestone_restart.py` | Starts a milestone over from the Plan tab, and rolls the project back one or more milestones. |
| `milestone_test.py` | Runs a milestone's last passed test or all its passed tests again from the Plan tab: the run, its output and the files it changed. |
| `finish_check.py` | The planner's word that the goal is reached, and the 🏁 Færdig-tjek: the facts without a model, the newest finished milestone's last test, and one model's points of the goal against it, worked out into a verdict. |
| `project_delete.py` | Removes a project from the list, and moves its folder to the Recycle Bin if you ask for it. |
| `project_add.py` | Adds a project from the web page: a folder on the PC (with an existing plan, or with a new goal) or one of the user's own GitHub repositories, downloaded with GitHub CLI. |
| `docfiles.py` | Lists and reads the documentation files behind the Dokumentation tab. |
| `liveproxy.py` | Proxy between worker and the model server (Ollama, Strata, Neutrino or a cloud provider), so the live view can watch the model write and a stalled cloud call can be restarted. |
| `strata_server.py` | Starts Strata when the worker needs it, and makes Strata and Ollama take turns on the graphics card. |
| `neutrino_server.py` | Runs Neutrino-2 on its own server: starts it when a task needs it, stops it after 10 minutes without use, and shares the graphics card with Strata and Ollama. |
| `kontekst.mjs` | Shows how much context the worker has used. |
| `bench.py` / `bench_cases.py` | The model test and its fixed test tasks. |
| `check.py` | Checks syntax, the page's JavaScript and all tests. `python check.py --install` runs it before every commit. |
| `worker_score.py` | After each milestone: a short review and a 1-10 score of each worker model, from attempts, failed tests, repeated calls and tool errors. Claude grades it by default (⚙ → Karakter til workeren). An all-local project gets a calculated score. Shown in the Plan tab. |
| `worker_lessons.py` | Learned rules per worker model: a recurring fault that the test review (or the report review in reverse engineering projects) sends the model's tasks back for, or a recurring weakness in its milestone scores, becomes a suggested rule, which you approve on the Worker-regler page. Kept in `worker-lessons.json` (not in git). The model test never uses them. |
| `speed_test.py` | Speed test: the same prompt, 3 runs per model, without tools. Average in tokens/s. Can be started under ⚙ in the web view. Also Antigravity's Gemini models through `agy` when it is installed. |
| `autostart.ps1` | Puts the shared web page in Windows' Startup folder, and makes a task in the Task Scheduler that starts it again if it closes. |
| `docs_sync.py` | Keeps README and wiki in step with the code after every commit, merge and pull in the main folder, via post-commit and post-merge hooks and DeepSeek; does nothing in a git worktree. |
| `profiles/` | dsh profiles for the DeepSeek cloud worker. |
| `examples/` | Example goal file (Danish). |
| `docs/screenshots/` | The pictures in this README. |
| `BRUG.md` | The full manual (Danish). |
| `README.md` / `README.da.md` | This overview in English / Danish. |
