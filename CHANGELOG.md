# Changelog

## Unreleased

- **◆ The Live and To-do tabs follow Antigravity while it works.** Before, they showed only its text. Now each model step
  gets its own card with the commands it runs, the files it reads, edits and writes, subagents it starts, failed tools, and
  the tokens it used. Antigravity's own step list (`update_steps`) shows in the To-do tab as the worker's list, with ✓ for
  the steps it has finished. Its reasoning is still not shown: Antigravity does not send it.
- **A subagent that keeps calling blocked tools now stops.** A read-only subagent kept trying to run commands for 29 minutes
  (over 300 blocked calls). After 3 blocked calls it must now write its answer from what it has read.

## What's new in 1.13

- **⚡ Antigravity's models in the speed test.** The speed test can now measure Gemini Helium, Neon, Carbon and Hydrogen through
  Antigravity (`agy`, your Google account), next to the Gemini API models, which are a different route with their own key and quota.
  They are not ticked by default, since each run uses some of the Antigravity quota.

## What's new in 1.12

- **◆ Choose Antigravity's model in the worker picker.** The Antigravity group now lists Gemini Helium (Medium and High), Neon
  (Medium and High), Carbon and Hydrogen, not only Helium. Neon and Carbon need a paid Google AI Pro plan. The choice is saved as
  `agy_model` (`ORCH_AGY_MODEL`) and used from the next task, like the other worker choices. Claude through Antigravity is not
  offered: its quota is small, and each call carries about 18,000 tokens of Antigravity's tool definitions.
- **🧹 A given-up task no longer leaves old reports behind.** When a task is given up, its work is put away with `git stash`,
  but git leaves files the project ignores. In a project that ignores `findings\`, the task's reports stayed and described code
  that was rolled back, and a later task failed its test on them again and again. Those reports are now moved to
  `.orch\rolled-back\<task>-<time>\`, where they can still be read, and the tasks of a split are told to make them again.
- **⏱ The Crew tab shows how long ago each of the three was called.** Under the name and level: "Sidst kaldt for 14 min siden",
  counting on by itself, or "På arbejde nu" while it works. Point at it for the exact time. Before its next call a character shows
  when it last finished a task ("Sidst brugt"), since the time of the call was not saved until now.
- **🔢 The live token count of planner and review calls is right.** It counted streamed pieces, and OpenCode Go sends about ten tokens
  a piece, so a review showed "tænker · 6.611 tokens" while the model had written 65,536. It now estimates from the text (about 4
  characters a token), and the line that ends the call uses the model's own count.
- **◆ Google Antigravity as a worker.** `--worker antigravity` (or worker = antigravity in the settings) runs every task with the
  Antigravity CLI (`agy`), like Claude Code does: no sandbox, the task's test is run directly, and the commit is made by the orchestrator.
  The model is `Gemini Helium (Medium)` by default: the free tier on antigravity.google/pricing includes Helium and Hydrogen only
  (Neon and Carbon need a paid AI Pro plan, and `Gemini 3.8 Flash` is not listed). Choose another in the worker picker (see above). The prompt is read from a file, so long prompts work. Antigravity's free quota is limited and can
  change, so a worker that runs out fails the attempt like any other failure. No quota check before a run.
  It has its own group in the worker picker and can be a ❤️ favourite. A leftover "Kun sky" setting is ignored with it, as with Claude
  Code, and the chip at the top of ⚙ shows its own model. Not in the model test.
- **🧠 A worker that thinks itself past the ceiling thinks less in the next attempt.** When one answer from the cloud worker hits the ceiling
  (65,536 tokens) before anything is written, the next attempt at the same task uses one thinking level lower, e.g. low instead of high
  for Nemotron 3.5 Super, and the log says so. The thinking counts in the ceiling, so asking for smaller pieces alone did not help.
  The next task starts at the chosen level again. Thinking is never turned fully off.
  The planner and the reviews do the same: a cut-off answer is asked for again one level lower, also when no level was chosen
  (a milestone review on DeepSeek v4.1 Flash was cut off three times in a row, costing about 20 minutes).
- **🔎 Larger text on the phone's Home tab.** Text, rings and buttons on the Home tab are 12 % larger on phone width. The PC layout is unchanged.
- **🐧 A plan with Linux test commands goes back to the planner once.** Some planners (Nemotron 3 Ultra in the model test) write tests with
  `grep`, `test -f`, `tail`, `/dev/null` or `echo $?`, which cannot run in Windows PowerShell 5.1 or always pass, so the task fails in every attempt.
  The orchestrator now sends such a plan back with the list of those tests and uses the answer if it has fewer of them. The log says what happened.
  It also catches `cd /workspace` (a Linux root folder), `||`, a lone `&` that starts a background job and `$!`, which all fail in
  PowerShell 5.1; the planner test counts them as unusable too. `sleep` and `kill` work there and are left alone.
- **🧠 The planner test is fairer.** A test command with Linux commands that Windows PowerShell cannot run (`grep`, `test -f`, `tail`, `/dev/null`,
  `if [ ]; then fi`) or that always passes (`echo $?`) no longer counts as usable, and the judge is told the tests run in Windows PowerShell 5.1.
  A test that runs the plan's tests through a test runner (`python -m unittest`, `pytest`) or after `cd folder` now counts as running a planned file.
  A planner call that gets no answer (timeout, overload) is shown as "nede, ikke målt" and is left out of the average, instead of counting as 0.
- **🧪 A task that breaks an older test is sent back at once.** After a task's own test passes, the tests of the milestone's earlier tasks run too.
  If one of them now fails (twice, so a test that only fails now and then does not count), the worker gets the task back with that test's output and is
  told to make both pass, or to update an outdated test to the new behaviour without making it weaker. Before, such a break was only found when the
  milestone ended, after its review. `ORCH_EARLIER_TESTS=0` turns it off.
- **📝 The documentation step no longer gets the blame for a test that never reads it.** When the milestone's gate is red after the documentation step,
  the orchestrator first looks at the red test: if neither its command nor the scripts it names (two levels deep) mention analyse.md, HANDOVER.md or
  `*.md`, the new text is kept and the gate is reported red for another reason, instead of trying three older texts. A test whose files are unclear is
  still treated as one that may read them.

## What's new in 1.11

- **🤝 The log says so when the subagents are turned off.** A run that starts with them off now has a line of its own about it. Before, it stood only
  inside the long line with all the settings, so it looked as if the worker just did not use them.
- **🔄 The phone changes tab by itself.** When the screen has not been touched for 10 seconds, Arbejde shows Overvejelser while the worker thinks and
  Live while it writes or uses a tool. It goes to Log for two things only: a test outside the sandbox (while it runs and 10 seconds after the result), and
  the start of the next task. A tab stays for at least 5 seconds. It waits while you have scrolled up, typed something or opened a window, and it never leaves
  To-do, or Log when you chose it yourself. The new Auto button beside the tabs turns it off, and the phone remembers that. The computer's page is unchanged.
- **💭 Overvejelser has its own tab on the phone.** Under Arbejde there are now four tabs: Log, Live, Overvejelser and To-do. The new one shows what
  the worker is thinking, live. The computer's page is unchanged: there the thoughts are still a column in Live.
- **✏️ A correction to a proposed milestone no longer throws the rest of the plan away.** The planner got only the text of the correction, not its
  own proposal, so it planned from scratch every time, and earlier corrections and good tasks could disappear. Now it gets its proposal and all
  corrections so far, and is told to change only what the new one asks for.
- **🧰 See what works in the background.** A new button, "I gang lige nu", opens a window with the programs the orchestrator has started:
  the worker, its commands, Ghidra, tests, model tests and documentation updates, with time, processor use and memory. It says whether each
  one works, waits, or waits for its turn (only one Ghidra runs at a time).
- **ℹ️ A missing file is no longer shown as a red error in the log.** When the worker looks for a file that is not there, the log names
  the file in a calm grey line. The same goes for reading past the end of a file. Real tool errors stay red.
- **✨ A 3D look on every tab.** Bubbles, buttons, cards, switches and bars now have light and shadow like the round gauges, on the
  computer and on the phone, and so do the windows that open on top (projects, questions, model choice, wishes, tips). Buttons go
  in when pressed. Nothing has moved or changed size.
- **📋 The plan is at the top of To-do.** "Plan fra overvejelserne" and "Skridt" have changed places, on the computer and on the phone.
- **🤝 The log says which model the subagents use, also with a worker in the cloud.** The line only named the model for a local worker. Now it says that they use the same model as the worker, and which one takes over when the worker is local.
- **🧪 A model that cannot start no longer gets 0 points in the model test.** When a test was stopped in the middle of an answer, the server needed a moment to let go of the graphics card. The next
  model in the queue was refused and got 0 points in every task within seconds. Now the test tries again for up to 3 minutes. A model that still cannot start is shown as not measured, with the reason.
- **🔀 A change of model no longer looks like work that was sent back.** When a cloud model did not answer or was too slow and another one took the task over, the first card in the
  log said "↻ sendt tilbage", as if the model had done a bad job. Now it says "🔀 modellen svarede ikke", "🔀 modellen var for langsom" or "⚠ kom ikke i gang".
- **⚡ Neutrino 2 can be chosen as local model.** It is Inkling 2 Mini compressed to 4.8 GB, so all of it is on the graphics card, with about 9 GB of 16 GB left. In the model test it was about as good as
  Qwen4 35B Compact on Strata. It is on the list as **Neutrino 2 · 128k**, as worker and planner and in the model test, once its program and model are fetched (see the README). The orchestrator starts
  its server when it is needed, stops it after 10 minutes without use, and lets it take turns with Strata and Ollama on the graphics card.
- **🛡 The guard no longer reacts to a comment that says "intet mocking".** It knew "ingen" and "uden", but not "intet", so a worker whose test had passed was told that it
  looked like cheating. It then changed the comment and ran the whole test again.
- **🧪 The log counts only the test runs that were run.** When a worker had used its 20 test runs and asked for one more, the refused one was counted too, so the log said 21.
- **⏩ The tests after the documentation step take less time when one of them fails.** The orchestrator then tries the older texts, up to three rounds. Each round now
  starts with the test that failed, so a round that still fails ends at once instead of repeating the long tests before it. A text is only accepted after every test has passed.
- **✂ An answer that is cut off no longer costs a pointless test.** When one answer hits the model's ceiling (32,768 tokens on Strata, the thinking included), the worker stops and what
  it was writing is lost. It was never told, so it could do the same again. Now the log says so, and the next attempt is told to write in small pieces and save each one. If nothing
  at all was saved, the test is skipped, for it can only fail. The attempt still counts, so a worker that keeps doing it ends at the planner.
- **⚙ New settings reach a task that is under way.** They used to wait for the next task, so a task that failed went on without the reviewer or worker you had just chosen. Now
  the run restarts itself between two attempts too. The next attempt still knows what went wrong, and the worker's unfinished changes stay in the project.
- **⏱ A review model that has gone silent no longer holds up the run for half an hour.** When a review on OpenCode Go or NVIDIA gives nothing new for 5 minutes, DeepSeek's own API takes it.
  A model that still thinks or writes may take its time. It is the same limit as for the cloud worker (`ORCH_STALL_S`).
- **🤝 A local worker's subagents can run in the cloud.** The switch on the Crew tab now has three choices: **Fra**, **Samme model** and **Sky**. With "Sky" the worker stays on the
  graphics card, and the helpers that read and search for it use the chosen cloud worker model, up to 3 at a time, while it goes on working. The files they read are sent to the cloud.
  With the cloud turned off nothing leaves the PC, and when the cloud does not answer, the helpers use the worker's own model for the rest of the attempt.
- **🔎 The milestone review sees the program first.** There is room for a limited amount of changes, and the files came in alphabetical order. In a big milestone the manuals and test
  data used the room, and the code itself was left out. Now the program comes first, then tests, data and documents, both in the diff and among the files shown in full.
- **🔎 A local worker no longer turns your reviews off.** Picking a model under **Lokal (dit grafikkort)** in the worker menu also set the cloud to off, and the reviewers in the cloud
  went with it. With a planner in the cloud it now picks **Kun til reviews**: the local model does the tasks, and your reviewers go on. The menu says `med sky-reviews` or
  `uden sky-reviews` at each local model. With a local planner, or when you have turned the cloud off yourself, everything stays on the PC as before.
- **📐 Strata Qwen4 35B Compact has more room for a plan.** An answer could be 32,768 tokens with the thinking, and Compact thought for 24,576 of them. A long plan was cut off, and
  Strata answered `502 Bad Gateway`. As planner it now gets 49,152 tokens. As worker nothing changes, and neither does any other model.
- **🛑 A task is no longer approved on its test alone when the guard has stopped the worker.** A worker that went round in circles was stopped half-way, but the test only
  looked at older files and passed, so the task was committed as done. Now the worker gets the task back, with a list of the files that are missing, and must
  hold its work up against each requirement. If it is stopped a third time, the planner decides what to do.
- **🛡 The guard also sees a worker that goes round in three or four calls.** It knew one call again and again, and two that take turns. A worker that did the same search,
  download and checksum over and over was not noticed. Now it gets a tip after three rounds, and is stopped after eight, as before (`ORCH_LOOP_ABORT`).
- **⏳ A Gemini worker waits at Google's limit per minute instead of stopping.** The free tier allows e.g. 15 calls a minute, and a fast worker used them in seconds. The
  attempt then ended with `kvoten er brugt op`, and the model test gave 0 to 22 points for tasks the model had hardly started on. Now the orchestrator learns the
  limit from Google's first refusal, sends the call again after the pause, and spreads the rest. A key without a limit is not slowed. The limit per day still stops it.
- **The automatic speed test of the NVIDIA models is gone.** The checkbox that tested them every 8 hours is removed. You can still measure a model yourself with **⚡ Test nu** or the speed test of several models.
- **⚡ The results board shows the speed of every tested model.** The badge with tok/s was missing for Strata models and most cloud models tested as planner, and for
  worker tests with only short answers. Where waiting is counted too, or a provider does not count the thinking, the number is too low and says so (`for lavt`, or a `*`).
- **🧠 A Strata model used as planner shows how far it is.** The page stood still until the whole answer was there, and then said `1 tokens`. Now it says e.g.
  `tænker · 6.639 tokens · 71 tok/s` all the way, in projects and in the model test. Strata holds the words back until the answer is checked, so they still come at the end.
- **🧪 Two model tests of the same local model can run right after each other.** A test said it was done a few seconds before the model had left the graphics card.
  The queue then started the next test too early, and its first attempt failed before the model had written anything. Now the card is free first.
- **⚡ Strata can also run the Compact build of Qwen4 35B.** It is smaller than Balanced, so more of it fits on the graphics card, but it is less precise.
  It is on the list as **Strata Qwen4 35B Compact · 128k** once Strata has downloaded it. Balanced is unchanged and stays the first choice.
- **⏱ A model test may take up to 60 minutes per task, and a timeout only stops that task.** The limit was 30 minutes at most, and a model that hit it on W5
  never got to try W6. Now its other tasks still run, each with a full hour of its own. 60 minutes is also the new default.
- **↻ Run one model test again.** Tap a task's points on the results board, e.g. `W2 100`, and tap again to confirm: only that task goes in the queue.
  The new result replaces the old one in the average. It works for planners (P1-P3) and workers (W1-W6), also for a task that was stopped or never run.
- **🚫 Right-click a reviewer in the top bar to turn it off.** The button gets a red disc with a black bar, and another right-click turns it on again with the
  same model. A left click still chooses the model. During a run it takes effect from the next task. With the cheat guard's judge off, the run asks you instead.
- **🔒 ▶ Start is locked while another project runs.** The button says which one, e.g. `🔒 MyProject kører`, on the front page and in the project list.
  Stop that project first, or press **➕ Kø** and the next one starts by itself.
- **A project can no longer run twice at the same time.** If the file that says "I am running" was lost, the project looked stopped and could be started again
  beside itself: tasks were done twice, and one run deleted the question the other one was waiting on. Now the run holds a lock that Windows releases when
  it ends, and a second run is refused, also from a terminal. **⛔ Nødstop** says so if the run could not be stopped, instead of showing it as stopped.
- **💭 Strata Glimmer 1.5 thinks at the medium level by default.** It used its highest level when no level was chosen, which made its answers long.
  A level chosen under **Worker-tænkning** still wins, and Glimmer in Ollama is unchanged.
- **📄 The file names in a task's details are links too.** When the box says `ANDROID E2E FAILED - se findings/android_e2e.txt`, a tap opens the report. It works in
  the test's lines, the attempts, the worker's answer, the review, the whole test output and the planned files, on the phone and on the computer, and the back button
  leads back to the task. When a test saves a report of the failure under `findings/`, that line is shown as well.
- **The reason a test failed is no longer just a heading.** A line such as `FEJLEDE DELE:` hid what came below it. Now the box shows the parts that failed.
- **🧪 The model test no longer waits for a project that has Claude as worker.** Such a project does not use the graphics card, but the test of a local
  model waited until it was finished. It still waits when the project has a local planner, or while a task on the local model is still running.
- **📖 Tap a file name in the log to see the file.** The names after `read`, `edit`, `write`, `apply_patch` and `grep` are links, in **Log** and **Live**.
  The file opens under **Dokumentation** with line numbers, on the phone and on the computer, and one tap (or the phone's back button) takes you back
  to the log. You see the file as it is now, not as it was when the worker opened it. From **Live** it opens at the lines the worker read.
  Hidden files, files that look like they hold keys, and files git ignores are not shown, except the tests' reports in `findings/`.
- **⏳ A countdown for the worker's attempt, on every tab.** The top of the page shows how long the attempt may still take, e.g. `⏳ 113:42`, and starts again
  with each new attempt. `×2` means the second attempt. It turns yellow at 20 minutes and red at 5, gets longer when the worker is given extra time, and
  stands still (`⏸`) while a test is reviewed. Tap it for an explanation. It is hidden when no worker is at work, e.g. during the final test.
  On the computer it stands in the middle of the top bar with larger text.
- **🔎 The cloud can be used for reviews only.** **Cloud-worker** has a new choice, **Kun til reviews**: your local model does every task, and the cloud
  models you have chosen still review the tests, the failures and the milestone. Before, turning the cloud worker off turned those reviews off too,
  so nobody read the tests. Picking another local model keeps the choice. A task that keeps failing is not moved to the cloud.
  The page also no longer marks a task ☁ when the local model does it.
- **🎓 DeepSeek Flash has one set of learned rules.** DeepSeek and OpenCode Go call the same model `deepseek-flash` and `deepseek-v4.1-flash`, so it had two
  sets, and what it learned in one place was not used in the other. Now they share the rules. Older tasks done without a rule do not count when
  the page shows if the rule works. If the two sets hold more than eight rules together, only the eight oldest are used until you remove some
  (**Mere → Worker-regler**).
- **🛡 The cheat guard warns the worker while it is still at work.** The guard used to look at the change only when the worker was finished, so a changed test
  file that is not part of the task, or a leftover mock, could cost a whole new attempt that starts with an empty memory. Now the worker hears it as soon as its own test
  passes, once per task, and can roll it back or say why it is needed. No model is asked. The guard before the commit is as strict as before.
  Claude Code as worker runs the test itself and gets no early warning.
- **A test that is almost done is no longer stopped by mistake.** A long test takes more time than the worker's command may wait, so the worker fetches the
  result afterwards by its number. When the number was missing or wrong, a new test was ordered, and that stopped the first one. Now it waits for the test it
  ordered last.
- **❔ The page explains the signs in the log.** **Mere → Hvad betyder ikonerne?** lists every icon with a short line about what it means, on the phone and
  on the computer.
- **🔎 Find årsagen helps again when another part of the test gets stuck.** It used to start by itself only once per attempt. If the worker got past that
  failure and then failed three times in a row on something else, no help came. Now it starts again when it is another part of the test, at most
  three times per attempt.
- **A test command that cannot run no longer costs three failed attempts.** Planners sometimes chain commands with `&&`, which Windows PowerShell does not
  know, or write a sentence instead of a command, and then the task fails however good the work is. `&&` is now rewritten to something PowerShell
  understands. Any other command it cannot run goes back to the planner before the worker starts. And when the planner looks at a failed task
  and says "try again", it can now correct the test command too, not only write a message to the worker. The log shows the old and the new command.
  A test that wants git to show a change in a file that `.gitignore` leaves out can never pass, so it goes back too. The planner is also told to keep
  test commands short, to check everything the task asks for and not just that a report exists, and to let them say what failed.
- **Two Strata models write faster on a 16 GB graphics card.** Inkling 2 Mini now always uses its drafter, a small model that guesses the next words: about 31
  tokens a second instead of 25 in short answers. In a long conversation (28,000 tokens) it makes no difference. Agents A1 keeps
  the memory of the conversation compressed, which leaves room for twice as much of the model on the card: about 17 tokens a second instead of 11 after
  more than 20,000 tokens. The numbers are from single short measurements. Both still have 128k context. It counts from the next time Strata starts with
  the model.
- **👾 The three characters work only when the worker sends out a subagent, as before 1.10.** Their fixed jobs (worker, tests and reviews, planner) are gone
  again: it is more fun when they seldom show up. Levels and numbers count subagents only.
- **A plan is no longer thrown away because the planner forgot an empty list of wishes.** When no 💡 wish waits, the plan is used as it is. When one does,
  the planner is still asked again, so the wish is not forgotten.
- **The task box next to the log says what has passed and what has failed.** At the top stands the result in plain words, and below it a line each for the test,
  the review, the guard and what was saved. Then the goal, the worker's answer, each attempt with the reason it was not the last one, the lines where
  the test says what passed or failed, and the review's important findings. An attempt where the test passed but the review or the guard sent the work back
  no longer looks like a plain pass. The diff and the whole test output are folded at the bottom. The Plan tab shows the attempts and the test's lines too.
- **Planner and worker can be chosen at the top when the project is stopped too.** The two buttons used to disappear when the run stopped, so the local
  worker model could only be found at the top of ⚙. They show what the next start uses. On the phone they are under **Mere**, as before.
- **Who reviews the work stands in the top bar on every tab** of the computer page, next to **Kun sky**: the five reviewers with their models. Click one to
  choose another model. The card on Hjem is gone. In a narrow window they get a line of their own.
- **The model test can run both sets of worker tasks in one go.** **Fuld test, begge sæt** runs the easy tasks W1–W3 and then the hard W4–W6; it can be chosen
  in the queue too, and so can the easy ones alone. The easy tasks could not be started from the page any more, only their old results could be seen. The sets
  keep a results table each. A model that already waits in the queue gets both sets in the place it has.
- **The temporary subagent timer on the Log tab is gone.** It was only there to find out whether the worker uses subagents by itself.

## What's new in 1.10

- **🎓 Worker-regler has its own page.** It is under **Mere**, on the phone and on the computer, and the rules are gone from the Orchestrator tab. New
  suggestions stand at the top and say that the rule is added and that nothing is replaced. Below are the learned rules per model (the model in use is folded
  out, and each shows how many of its 8 places are taken), your own rules and the fixed rules. Press a rule to see why it is there, whether it helps, and
  to change or remove it. The yellow number on **Mere** leads straight to the suggestion.
- **Your own rules have a switch each** instead of one text field with `//` in front. The switch turns the rule off without deleting it, and rules you have
  already written work as before. A rule of several lines is switched off as a whole.
- **A cloud model can describe pictures and video for the worker.** Choose **☁ HY4 Flash** (OpenCode Go) under **Billeder og video** on the Orchestrator tab.
  It answers in a few seconds, uses nothing on the PC and only a little of the subscription. The pictures are sent to the cloud. When the cloud is turned off in
  the project, the key is missing or it does not answer, `qwen2.5vl:7b` takes over.
- **A big yellow button at the top while a reviewer works**, like the purple one for the planner: TEST REVIEW, RAPPORT REVIEW, MILEPÆL REVIEW, FEJL REVIEW,
  WORKER REVIEW, SNYDVAGT and FÆRDIG-TJEK, with a clock. Press it to see what the reviewer writes. Claude's grade of the worker can now be followed live too.
- **A learned rule shows whether it works.** 🟢 its fault comes at most half as often as before, 🟠 a little less often, 🔴 as often or more, ⚪ too early to
  tell. Press the rule to see the numbers. They count only the fault the rule was written against: after each milestone the model that suggests the rules
  says which of the new faults that was (at most three short questions). This replaces the old numbers, which counted every task sent back, whatever the reason,
  and could make a good rule look bad. The colour is a hint: the page suggests, and you decide. If you change a rule's text, its measuring starts again.
- **The planner is told when a finished milestone leaves a red test.** A later task can break the test of an earlier one. The orchestrator saw it when it
  documented the milestone and sent you a push message, but the planner of the next milestone did not get to know. Now it gets the test and its output, and is asked to
  plan one task first that finds out whether the product or the test is wrong. The test may not be deleted, skipped or weakened.
- **The log no longer goes silent while a milestone's tests run again.** They run after the documentation is written, and some take many minutes. The log now
  says once a minute which test is running and for how long, so it does not look as if the orchestrator has crashed.
- **Two more local models for Strata: Inkling 2 Mini and Agents A1 35B.** They are in the list of local models when they are fetched (see the README).
  Inkling writes about 2.5 times as fast as in Ollama and got 97 points in W4; Agents A1 got 91 and is no faster. Neither finished the hard W5 within
  30 minutes, so Qwen4 35B is still the best local worker.
- **👾 The three characters have jobs of their own.** They only woke up for subagents, and those are rare now. BitCruncher is the worker and counts the lines
  and tokens it writes. J-Rod is the tests and the reviews and counts tests, faults and how often the worker was sent back. Boo is the planner and
  counts milestones and deleted lines. The one at work moves at the bottom of the page. They keep the levels and numbers they had, each has a new badge,
  and a subagent still gets one of them. It is only for fun and uses no tokens.
- **Local tasks are planned for 64k when no worker model is chosen.** `qwen4-35b-64k` is now the default local model, and the planner is told its real size
  instead of 256k, so tasks do not become too big for it. A project that only uses the cloud still plans for 256k. The local speed test uses the same model.
- **Hermes is gone as a worker.** The worker is now `dsh` (a local or cloud model) or Claude Code. `--worker hermes`, the Hermes choices under ⚙ and
  `ORCH_HERMES_MODEL` and `ORCH_HERMES_PROVIDER` no longer exist. A project that had Hermes chosen goes on with dsh by itself.

## What's new in 1.9

- **The scout before big tasks is now off by default.** In 36 measured tasks the worker read the same files again afterwards, so the scout gave no clear
  help and cost about 48 seconds each time. A project where you have turned it on yourself keeps it. **🧩 Spejder før store opgaver** on the 👾 Crew tab or
  under ⚙ turns it on (`ORCH_SCOUT=1`). The characters on the 👾 Crew tab are therefore at work less often.
- **🔎 Find årsagen: when the worker is stuck, Claude looks for the cause.** The button is under 📝 Tip while a task runs. Claude reads the project's files,
  screenshots and every test run of the task, also files from earlier tasks, and says why the test fails and how sure it is. It can only read: no
  commands, no changes, no web, nothing outside the project folder, and not files that usually hold keys. You read and can edit the message before you send it
  to the worker; nothing is sent by itself. It is one larger call on your Claude subscription, only when you press. Claude has not run anything, so it can be
  wrong. A project that keeps everything on the PC is not sent to Claude.
- **Claude looks for the cause by itself after three equal failures.** The orchestrator counts the test runs itself, which costs nothing. When the same part of
  the test has failed three times in a row, 🔎 Find årsagen starts while the worker goes on, at most once per attempt. If Claude is quite sure, the worker
  gets the answer as advice from Claude, which ranks below the task and your own messages. If not, nothing is sent: you get a push message and can
  read it under 📝 Tip and send it yourself. An answer is dropped when the test no longer fails in the same way. It is on by default and uses your Claude
  subscription; **🔎 Find årsagen af sig selv** on the 👾 Crew tab or under ⚙ turns it off (`ORCH_AUTO_CAUSE=0`). The answer shows how many tokens it used.
- **The planner's tip no longer says "på rette kurs" when the worker is stuck.** When the same part of the test has failed three times in a row, the answer is
  **🧩 Sidder fast** (or "kører i ring" / "på vildspor"), and it points to 🔎 Find årsagen. The numbers in the test's output may differ from run to run.
- **A finished project says "🏁 færdigt", and why.** When the planner finds that the goal is reached, the page shows that with its reason instead of
  "stoppet". Start then asks what you want: check that it is finished, write a new wish, archive it, or let the planner plan anyway. A new wish or a changed
  goal makes the project start as usual again.
- **🏁 Færdig-tjek: is the project really finished?** It is in the project list and behind Start on a finished project, and runs only when you press it. It runs the
  newest milestone's test now, and lists tasks that were given up, open wishes, important review findings and work that is not pushed. Then one model holds
  the goal up against that and `HANDOVER.md`: met, missing, or something only you can do. **💡 Lav til ønske** makes a wish of what is missing. A failed test
  or an open task always means "not finished", whatever the model says. It has not read the code, so its part is an estimate. Claude Opus does it unless you
  choose another under ⚙ → **Hvem laver færdig-tjekket** (`ORCH_FINISH_JUDGE`).
- **📦 Arkivér puts a project away without losing anything.** It leaves the project list and stands under **Arkiverede** at the bottom, where **↩ Hent frem**
  brings it back. Its files are not touched, and its scores for the worker models still count. **🗑 Slet** now says that removing a project drops them.
- **Favourite models.** Click the heart ♡ next to a model, and it stands at the top under **❤️ Favoritter** when you choose a planner, a worker, a cloud model
  or a reviewer. The model lists under ⚙ and the lists for a new reverse engineering project show the favourites first too. They are saved on the PC, so the
  phone and all projects have the same ones.
- **Switch one of your own rules off without deleting it.** Put `#` or `//` first on a line under **Ekstra regler til workeren** on the Orchestrator tab. The
  line stays there, but the worker does not see it, and the page says how many rules are off. Remove the sign to use the rule again.
- **A big PLANLÆGGER button at the top while the planner works.** It is on every tab, on the phone too, and says what the planner is doing and for how long.
  Click it to read what the planner writes on the Plan tab. It is gone when the worker or a reviewer is at work.
- **The log no longer shows a task's start twice.** A click on Start, Pause or Nødstop started one more status update beside the one already running, and two at
  the same moment drew the same lines twice, for example an empty "↻ sendt tilbage" card above the real one. Now there is only ever one.
- **The computer has a new dashboard.** The tabs are a menu on the left: **Hjem**, Log, Live, Plan, 👾 Crew and **Mere**, which gathers Reviews, Orchestrator,
  Dokumentation, System og forbrug, Indstillinger and Modeller og test. **Hjem** shows it all on one screen: what happens now with six gauges (the planner's
  context is new here), the milestone, the newest events, the planner and the worker, **Lige nu**, **Det store billede** and who reviews the work. On the other
  tabs the status is one line, so the log, Live and the plan get more room. The buttons and the crew stand at the bottom of the menu on every tab. It replaces
  the old page, also on a tablet, and **Lige nu** and **Det store billede** are now kept up to date in a narrow window too.
- **The windows on the computer can be dragged bigger or smaller.** Drag the small bar between two windows on **Hjem**, **Live** and **Log**
  to change their width, and the bar under a window on Hjem to change its height. On a very wide screen the bar at the right edge of Live makes all of it wider.
  A double click on a bar gives the standard size back, and **Mere → Nulstil vinduernes størrelse** does it for all. Each browser remembers its own sizes.
- **A wish there was no room for comes along by itself next time.** Before, the planner's "no room, take it later" put the wish aside for good, and the
  project could be called finished without it. Now it keeps waiting, and the list says for example "venter, ikke plads i M4". Only a wish that cannot be done,
  or that there was no room for three times in a row, is put off (**udsat**); then you get a push message with the reason and choose Ret, Prøv igen or Slet.
- **A stopped scout no longer stands as "at work".** When the scout before a big task was stopped or failed, its character stayed on the 👾 Crew tab and in the
  bottom bar as "På arbejde nu: ukendt opgave" until the next task. It now leaves at once. When the page does not know a helper's task, it shows the helper's name.
- **A deleted wish leaves the list at once.** Under 💡 Ønske, **Slet** and **Prøv igen** now update the list right away on the computer too. Before, the old line
  stayed until you clicked somewhere else.
- **The worker's own subagents have a switch.** **🤝 Workerens egne subagenter** on the 👾 Crew tab, next to the scout's, turns on or off the helpers the worker
  sends out itself; it is also under ⚙ (`ORCH_SUBAGENTS`). Off, the worker does not get the tools at all. Only with the dsh worker, from the next task.
- **The scout has a switch, and it stays home when the worker runs a local model.** **🧩 Spejder før store opgaver** on the 👾 Crew tab turns the helper before
  a big task on or off; it is also under ⚙. A local model takes over a minute per call, so the worker waited several minutes for the scout. Now the worker
  starts at once on a local model, also when the switch is on. In the cloud nothing changes: it still takes about a minute.
- **Add a project from the web page.** **➕ Tilføj projekt** in the project picker works on the phone and the computer. **Fra computeren** browses the PC for the
  project's folder. **Fra din GitHub** lists your own repositories, also the private ones, and downloads the one you choose; one that is already on the PC is
  used as it is. Then you write what should be done, and the project is on the list. A folder that already has a plan goes on where it stopped. A folder that
  is not a git project becomes one, and its files are committed on the PC only. GitHub needs GitHub CLI on the PC, logged in with `gh auth login`.
- **The log no longer says "venter · 0 tokens" while Claude thinks.** Claude does not show its thoughts, so a long planning looked stuck. The line now says
  "tænker · plejer at tage 16–28 min i alt": how long the newest three finished calls of the same kind took in this project.
- **The phone has its own dashboard.** It no longer is the computer's page squeezed together. **Hjem** shows it all on one screen: what happens now,
  three gauges (the worker's and the planner's context, and VRAM), the milestone, the crew at work, the buttons and the newest events. The tabs are at the bottom,
  within reach of the thumb: Hjem, Plan, Arbejde (Log, Live and To-do), 👾 Crew and Mere (models, Reviews, Orchestrator, system and settings).
  The phone's back button goes one step back instead of leaving the page, and a tap on a gauge tells what it shows. Pause is
  called **⏹ Stop** there, also in the project picker. The computer's page is unchanged.
- **See the picture behind a 👁 line in the log.** Tap a line such as "billede … beskrevet af qwen2.5vl:7b" to see the picture, what the worker
  asked and what the vision model answered. A copy of what the model saw is kept (the newest 200 per project), so it is right even when the
  file is overwritten later. A video shows the frames the model got. Older picture lines show the file as it is now, without question and answer.
- **The planner checks the worker before it sends a tip.** While a task runs, the button under 📝 Tip is now "Bed planlæggeren tjekke workeren".
  The planner sees the worker's newest steps and thoughts, the changes so far and the last test, and decides: on track, going round in
  circles, or on a wrong way. A worker on track gets no tip; else the tip is sent at once, as before. The sheet shows the verdict and
  why. When no task runs, the button gives a tip about the project as before. Tried with Claude Opus on five real situations: the two
  where the guard had stepped in got a tip, the three others did not.
- **The web page starts again by itself.** If it closes, Windows starts it again within a minute, and it no longer ends with the program it was
  started from. Run `autostart.ps1` once to turn it on. `web --stop` still keeps it down, and the new `web --restart` restarts it without touching the
  projects that run.
- **The top of the page names the agent as the log does**: "BitCruncher læser prompten" instead of "Subagent spejder". The same on the Live tab, and
  the field no longer runs past the edge of a phone.
- **A message you send before a task starts is followed too.** It stood only once, in the middle of the worker's long instruction, and was easily
  overlooked, such as "use sub_agent for help". It now goes with every model call, as a message you send while the worker works. Tried
  with DeepSeek V4.1 Flash on a small task: 0 of 3 workers used a subagent before, 3 of 3 now.
- **The Log shows which agent is at work.** Every line from an agent now has its name, such as Boo, where it said only "spejder" and looked like a kind
  of tool call. Its first and last line say "agent · spejder".
- **The chosen failure reviewer is no longer shown as an error.** At start the Log says who reviews failures, and the line was red and counted under
  "Fejl" only because its name has the word in it. The lines for the milestone, failure and worker reviewer and the cheat guard now look like the
  one for the test reviewer.
- **The model test says which provider ran the model.** Some models are at more than one provider, such as Kimi K3.1 Pro at NVIDIA and OpenCode Go.
  Each result now shows it, also in the comparison of all models. The same model at two providers is two rows, where the results were put together before.
- **OpenCode Go has its own heading when you choose worker.** Its models were far down one long list that never said "OpenCode". The list now has a
  heading for each provider, as for the planner, and OpenCode Go comes right after DeepSeek.
- **The model lists show what costs most.** When you choose planner, worker, cloud model or reviewer, the two OpenCode Go models that use least
  of the subscription are marked "billigst" and the two that use most "dyrest". It is ranked by how many calls the subscription lasts
  for, as each model has its own limit. DeepSeek's own models are marked "koster kredit". Point at a mark to see the token prices.
- **OpenCode Go can plan, code and review.** With a Go subscription and its key in `OPENCODE_GO_API_KEY`, choose OpenCode Go as planner,
  cloud worker, reviewer or in the model pool: DeepSeek V4.1 Flash (default), GLM 5.3, GLM 5.3 Flash, Kimi K3.1 Pro, Hy4 Flash and
  MiMo V2.6 Flash. Go has a limit for 5 hours, a week and a month. When one is reached, DeepSeek takes over with its own key, so the
  run goes on, and that costs DeepSeek credit; `ORCH_NO_FALLBACK=1` prevents it. ⚙ → System shows how much of the limits is used.
  Nothing changes until you choose it.
- **Click a reviewer to choose its model.** The five lines left of the project's name open the same kind of picker as Planner and Worker: test,
  milestone, failure and worker reviewer, and the cheat guard. Each can have its own model: Claude Opus, Sonnet or Haiku, DeepSeek Flash or
  Pro, NVIDIA, Gemini or a local model (not for failures, as the worker's model is on the graphics card then), and each can be turned
  off. Until now only the test reviewer had a real choice. The lines show the model, and a choice that a running project has
  not taken yet is amber with an arrow. The same choices are under ⚙ → Kontrol, also on the phone. Nothing changes until you choose.
- **Run a milestone's test again from the Plan tab.** Each milestone has a new card, 🧪 Milepælens test: one button runs the last test the
  milestone passed (often all gates in one), another runs all its tests. It runs outside the worker's sandbox, as the orchestrator
  does it, on the project as it is now. You see what the test wrote and which files it changed, and you can stop it. It waits for
  no page: close it, and the result is there later. While the project works, the buttons are off, as the test would disturb the
  worker; a run that is started during a test waits for it.
- **Claude gets its whole instruction, and the model you chose.** On Windows, everything after the first line of the instruction was lost when the
  orchestrator asked Claude, and so were the chosen model and thinking level. This hit Claude as planner, the cheat guard and the
  score of the worker. Claude as worker was not affected. Claude may now use more of your subscription, as it really runs with
  the model and level you have chosen.
- **Claude can review tests and reports.** Choose it under ⚙ → Kontrol → Hvem laver test- og rapport-review, and Opus, Sonnet (default)
  or Haiku below it. It runs on your subscription, never on an API key. When Claude does not answer, or the limit is reached,
  DeepSeek takes the review.
- **The top of the page shows who reviews what.** On a wide screen, the empty space left of the project's name has five lines: test, milestone,
  failure and worker reviewer, and the cheat guard, each with its model. The one at work is blue, and pointing at a line tells what
  it does. A running project shows what it runs with, not what is saved for later.
- **Reverse engineering of machine code is faster, and helpers can take part.** Ghidra was started again for every look at a
  function (7-10 seconds), though nearly all of that was the start. The code of all functions is now saved when the project is made,
  one file for each in `work\code`, with the function's callers, calls, strings and constants at the top. A look takes 0.1 second,
  and a subagent, which can only read and search, can now search the whole program. Only in new projects.
- **The worker sees the rules of a reverse engineering project.** It only got the first 600 characters of the goal, so the rules
  (never start the program, stay away from copy protection) and the report format were cut off: in one project 17 of 25 attempts did
  not have the first rule. They now have their own part in the prompt, also in existing projects.
- **"Only the local model" keeps a reverse engineering project local.** The cheat guard could ask Claude about a change it found
  suspicious. In such a new project it now asks you instead.
- **REA can no longer hold up a new reverse engineering project.** Its limit of 5 minutes stopped the `.cmd` file but not the
  program behind it, and then waited for that. Now everything it started is stopped, also when the project cannot be made.
- **Craft Anything is off in new Amiga projects.** It cannot read the Amiga's processor, but its tools took about 4,300 tokens of every
  model call. In an existing Amiga project you can turn it off under ⚙ → Kontrol.
- **The crew has a page of its own (👾 Crew).** BitCruncher, J-Rod and Boo each have a profile: a big picture, a made-up story,
  a level with a title, badges, and numbers from their real work: tasks solved and failed, files opened, tokens, the fastest task
  and how often they were caught wanting to do more than read and search. J-Rod is now 👽, also in the log, and his tinfoil hat grows
  with his level. Each card says how many times that one has been at work. Who gets a job is drawn by chance: at first the one with
  the fewest got it, and the three numbers stayed the same. A tap on a character in the bottom bar or the log opens its profile; the
  tab itself is only on the computer. It is only for fun: nothing in it changes what a subagent does or is told. The numbers are
  shared by all projects, start at zero and are kept in `crew.json`.
- **A helper goes out before a big task.** When the files a task names hold 50 KB of text or more, the orchestrator first sends out
  a helper of its own (🧩 *spejder* in the log). It can only read and search, and its short list of the places to change goes
  into the worker's prompt. The worker had filled its context with those files before its first change, and neither the rule in
  the prompt nor the reminder made it use a helper. It has 8 model calls and 6 minutes; if it fails, the worker starts without it.
  It counts for the crew, takes about half a minute, and does not make the worker's context smaller. It is off by default (see above),
  and `ORCH_SCOUT_MIN_KB` sets the limit. Only with the dsh worker and the live view.
- **The DeepSeek worker keeps more of its context.** 131k of its 256k was set aside for each answer, so dsh began to remove old
  text at about 90k. The largest answer in three tasks was 22k. The worker now sets 65k aside, as with the other cloud models,
  and keeps about 155k. The planner and the reviews still have 131k. `ORCH_CLOUD_MAX_TOKENS` sets both.
- **The reminder about subagents comes only when it fits.** It also counted the files that the task itself names, and the worker
  has to read those to change them. In one night it came five times, and the worker ignored it every time. Now only files the
  task does not name count.
- **The dsh worker reads large files in parts.** It read several of them whole at once, dsh then removed most of the text from the
  context again, and the worker had to read it once more. The prompt now says: above about 400 lines, search first and read only
  those lines.
- **The log says that the worker waits for a test.** It said "worker arbejder … mellem modelkald" while the test ran. Now the
  order says how long the test may take, and a line each minute says how long the worker has waited for the test or its review.
- **A subagent can only read and search.** The rule in the prompt was not enough: five of the first seven were sent to run
  tests, and later two of three to write files. A subagent now has no shell and no tool that writes, so it cannot change files,
  run commands or run the task's test. A call to such a tool all the same is held back (🛡 in the log). This needs the live
  view, which is on unless `ORCH_NO_LIVE` is set.
- **Two subagents with the same task are two.** The second was shown as the first one going on, with its name, time and character.
- **The worker is told where a subagent's answer comes.** One looked for it as a background job, got an error and thought it was lost.
- **A PAUSE file can no longer end a run with an error.** That happened when the file was read-only or open in another program,
  and when a pause was cancelled on the web page in the moment the run saw it. A cancelled pause is now ignored, and a file
  that cannot be deleted still pauses the run and says so in the log.
- **The guard knows the test's real result.** Its tip to a worker that repeats itself once said that a failed test had passed:
  it had seen exit code 0 from the worker's own background job. The tip and the review behind it now get the result of the
  newest sandbox-less test run from the orchestrator itself, and whether files have changed since.
- **A worker may not stop your programs.** One that cleaned up after its test browsers stopped every process called "chrome",
  also the user's own browser. The rules now say: only what you started yourself, by process id. For the dsh worker and its
  subagents, a command that stops programs by name is also held back before it runs (🛡 in the log). A script file that does
  it is not seen.
- **The subagents have faces.** While a subagent works, a small pixel character stands in the bottom bar and says what it does:
  BitCruncher (an 8-bit man), J-Rod (an alien) or Boo (a ghost), one for each. Tap it to see its task. The same character
  stands on the subagent's rows in the log, with its name where it starts and ends.
- **The dsh worker no longer gets the goal and skill tools.** They were hardly ever used, but their descriptions went with
  every model call (about 570 tokens).
- **Your message to the worker is less in the way.** It goes with every model call of the task, because dsh does not keep it.
  After the first three calls only the message itself is sent, and the worker is told not to mention it again; before, it
  commented on the message in almost every call. The Live tab no longer calls a reminder from the orchestrator a message
  from the user.
- **The dsh worker is reminded of its subagents.** When it has read 8 different files itself without sending a helper, the
  orchestrator adds a short reminder to its next model calls, once in an attempt. The rule in the prompt alone was not
  followed. The log shows a 🧩 line when it happens.
- **The number on 📝 Tip no longer hangs.** It counted messages for tasks that were finished or skipped, which the
  worker never gets. A message sent between two tasks could also land on an old skipped task; now the next task gets it.
  The list now says when a message never reached the worker, and it can be removed there.
- **The dsh worker is told more firmly to use subagents.** It must send a helper first when it would otherwise read more than
  about 8 files, or a very long file or log, to understand something. A helper may never run the task's test: one attempt had
  helpers run an 8-minute test four times.
- **Ready for dsh 0.3.** Its new `apply_patch` tool changes several files in one call and names them only in the patch text.
  The log, the Live tab's plan and the handover to the next attempt now show those files.
- **Fewer tools for the dsh worker.** `workflow`, `subagent_fork` and the browser (an MCP server called `mcp-browser`) are off
  for the worker: in 661 attempts the first two were never used and the browser once. That is about 2,600 tokens less in
  every model call. Your own dsh profile is not changed.
- **Hermes as worker stays on the local model.** Without a chosen model it ran on Hermes' own default, which can be a cloud
  model; now it is `qwen4-35b-64k` through Ollama, and Hermes is told to use Ollama. The prompts also give the context of
  Hermes' model, not of the model chosen for dsh.
- **The Live tab shows the tool call in the card's header.** Each model call's card shows its newest tool call under the title,
  and the header stays in view while a long answer scrolls past it.
- **Qwen4 35B reads images, and now videos too.** The worker's image tool uses `qwen4-35b` in place of `qwen2.5vl:7b`; a video
  is read as 8 frames, without sound. An already loaded Qwen4 is used as it is, and Strata frees the graphics card meanwhile.
- **A chosen worker shows until it is in use.** A small yellow button under the worker's tok/s names the model you picked,
  until the run takes it at its next task.
- **Waiting is not stopped as a loop.** A worker that asked for its test's result many times in a row was stopped after about
  three minutes; now that takes half an hour of the same wait. The worker is told to wait instead of asking again and again,
  and identical rows in the log become one row with a counter.
- **The bottom buttons stay above Android's navigation bar.** The installed app is held to the visible screen and no longer
  draws the page under the bar.
- **Important messages in the bottom bar.** A model switched because of its quota, a provider that is down, the used-up budget
  and loops are shown large for 12 hours, or until you tap them away.
- **A quieter bottom bar.** It shows the milestone's passed tasks and estimated time left, and the task's time and attempt; planner and worker, context, speed and cost are gone from it.
- **A used-up quota (429) now moves the task to another model.** The error was missed when the worker had already answered or
  changed files, and the attempt counted against the task. It now goes to another model of the pool, else to DeepSeek.
- **The tool call was often missing from the Live card header.** It was only set on the last card of each piece of text read.
- **Keys typed before a question no longer answer it.** An old Enter or letter in the console could approve a milestone or commit.
- **New files are no longer missing from the review of a failed test.** Pictures and other skipped files used up the 20 places.
- **Choose the vision model.** A card on the Orchestrator tab switches between Qwen4 35B and `qwen2.5vl:7b` for all projects.
- **A tab for the worker reviews.** »⭐ Reviews« shows each model's average grade and every review across the projects, newest
  first, with filters for model, project and grades under 6.
- **Fewer models to choose from.** GLM 5.3 Flash, Laguna XS 2.1, Kimi K3.1 Pro, Step 5 Preview and Inkling 2 Small are no
  longer offered for NVIDIA, and the vision model (`qwen2.5vl:7b`) is no longer listed as planner or worker.
- **The info panel can say why a test failed.** The planner now also reads the output of the task's newest test run; before, it
  only saw in the log that the test had failed.
- **Temporary, for debugging: a timer on the Log tab** shows the time since the worker last sent out a subagent; the mouse over it, or a tap on
  the phone, shows the last five. It will be removed again.

## What's new in 1.8

- **Strata models can be chosen as planner,** also in the model test. A Strata model that cannot be used because the worker has
  another one is greyed out in the list, with the reason.
- **Kun sky (cloud only) can be switched on and off from the top of the page,** next to the models.
- **The loop guard also sees two calls taking turns** (A, B, A, B), not only one call again and again. The worker gets the tip
  after three rounds and is stopped after eight.
- **A rule suggestion is not lost when the judge cannot answer** (not logged in, no credit, no network): it is asked again after
  the next milestone.
- **The documentation sync works with git worktrees:** it does nothing there, and runs when the work is merged or pulled into the
  main folder. Run `python docs_sync.py --install` once to get the new hook.

## What's new in 1.7

- **The cheat guard now works for file names with æ, ø or å.** Git wrote such names as codes, so the guard did not find the
  file: a test that was turned off or emptied there went through unnoticed.
- **A change to such a file after a passed test is tested again.** The earlier test result could be reused, and the change was
  committed without having been tested.
- **A test renamed to something that is not a test is caught,** and counts as a deleted test: you decide. A renamed test
  that lost all its checks is caught too.
- **Craft Anything:** a relative path out of the project folder is refused whatever the parameter is called.
- **The test review gets a new test file once,** not twice (the file and then every line again as a diff), which saves tokens.
- **A web request with an unexpected body** no longer breaks off without an answer.
- **Only one project runs at a time.** The choice **Kør samtidig** (run side by side) is gone. Press ▶ Start while another project
  runs, and you can pause the other one first; the new one then starts by itself. The project queue works as before.
  `python orchestrator.py run` in a terminal is refused while another project runs.
- **A cloud model that is too slow no longer uses up the task's time.** When the worker waits a minute or more for the model's first
  output four calls in a row, the task moves to another model and the attempt does not count: a free model from the pool first, then
  local Strata, and paid DeepSeek last. You get a push. `ORCH_SLOW_WAIT_S` sets the limit; `ORCH_NO_FALLBACK=1` turns the move off.
- **A worker that is writing when the time is up gets a third more time**, at least 10 minutes, once per attempt.
- **The planner is told when the time limit stopped a task**, with the time spent waiting for the model and the context used. Before,
  it had to guess, and could split a task that was not too big. The next attempt is told to go on from the files that are there.
- **Notes survive when a task is split.** New notes the worker left in `findings/` are committed for the smaller tasks. They used to
  end up in git stash, while the new tasks told the worker to read them.
- **The bar with Kørsel, Modeller og test, System and Alle on ⚙ is easier to find.** It now has a blue tint, a border and a shadow.
- **Change the goal, or add to it, on the Plan tab.** The goal card has the button **✏️ Ret eller tilføj**, so a new project's goal
  can be put right before the first start. It also works later, while the project is stopped; the change counts from the next
  milestone that is planned. Text you have not saved is kept if the sheet closes by accident.
- **The planner's tip goes straight to the worker.** Ask for a tip on the page, and it is sent as soon as it is ready, also when the
  sheet is closed. You can take it back until the worker has seen it. A tip that is not about the coding is only shown to you.
- **Strata as local worker.** [Strata](https://github.com/Niko1221/Strata) runs Qwen4 35B about twice as fast as Ollama on a 16 GB
  graphics card. When it is installed, **Strata Qwen4 35B · 128k** can be chosen as worker on ⚙ and in the model test. The
  orchestrator starts it by itself and makes Strata and Ollama take turns on the graphics card.
- **Strata Glimmer 1.5 Abliterated · 128k** is a second Strata model for the worker and the model test. The orchestrator starts Strata
  again when the worker needs the other model.
- **A cloud model left over from another provider no longer breaks the cloud worker.** After switching from Gemini to NVIDIA the run
  asked NVIDIA for the Gemini model, got a 404 and moved to DeepSeek, which costs money. The provider's default model is used now.
- **Change planner, worker and cloud from the top of ⚙.** The three fields are now buttons that open the model picker. The cloud
  button chooses when the cloud is used and which cloud model. With "kun sky" the worker button shows the cloud model that does
  the work, not the unused local one. The planner picker now lists every local model.
- **The worker's tokens per second are shown again for fast models with short answers.** Only calls that write for at least 3
  seconds are timed, which Gemini Flash Lite hardly ever does. The header now keeps the last measurement across attempts with the
  same model, and otherwise shows the model's newest speed test, marked ≈.
- **See how long a tip has been on its way, and stop it.** The tip sheet shows the waiting time and, with a local planner, why it
  can take minutes: the local model answers one question at a time. **⏹ Stop tippet** drops the tip and its place in the queue,
  so you can ask again at once, for example with another planner.
- **The guard's tip now reaches a model that goes round in circles inside one answer.** The tip only came with the next model
  call, so a model that repeated itself in one long answer never saw it and ran until the time limit. That answer is now cut off
  and asked again with the tip, inside the same attempt (at most twice per answer, and not once a tool call has started). If the
  attempt fails anyway, the next one is told what the worker got stuck on.
- **A worker that waits for a job is left alone.** Eight equal "wait for the job" calls in a row stopped the worker. Now it takes 40,
  and the waiting sends no push message.
- **The cheat guard sees more.** It now also reacts when a test the task names is deleted, when all the checks are gone from a test,
  and to words like `use_mock` and "temporary debug".
- **Reports about machine code are no longer listed as reviewed without a word.** The report review needs source code to compare with.
  In a project with machine code the log now says that it is skipped.
- **No window when the planner is asked.** Asking for a tip, a precise wish or advice on a question no longer opens a black
  window on the PC.
- **Model test.** A missing key is now reported with the right provider's name, and the second attempt no longer goes to Claude
  when a project's settings say so.
- **Google Gemini as planner, cloud worker and test reviewer.** Set `GEMINI_API_KEY` as a user environment variable and choose
  Gemini where you can choose NVIDIA, also in the model pool, the model test and the speed test. Six models have a free quota;
  Gemini 3.8 Flash is the default. At the limit per minute the planner and the reviewer wait as long as Google asks. When the
  day's quota is used up, the cloud worker and the test review move on to DeepSeek.
- **An old error no longer stays on the reverse engineering sheet.** The error from the last try goes away when you choose other
  files or edit the list, so it does not look like the new files failed. If the next try fails, its own error is shown.
- **Pick a whole folder in reverse engineering.** On the PC, in the page's file list or from another computer. The programs in the
  folder are found automatically, with the main program first and common libraries and uninstallers left out. Up to 8 are put in the
  field, where you can edit the list. From another computer only the chosen programs are sent, not the whole folder.
- **Review before start when a project was changed elsewhere.** If something was committed or changed in a project outside the
  orchestrator since its last run, "Vis", "Start" and "Kø" are locked in the project list, and only "Review og vis" can be
  pressed. The planner then compares the open tasks and the milestones with those changes: what still fits, what must be
  adjusted, what is already done. After that the project can be started, and one tap gives the corrections to the worker.
- **Amiga disks and programs in reverse engineering.** Pick one or more `.adf` files, a zip with them, or an Amiga program itself.
  The programs are found on the disks (up to 8 from each) and analysed with Ghidra as 68000 code, also functions that are only
  called through a pointer, and the hardware registers have their usual names. Disks with a game's own file system cannot be read.
- **Several files in one reverse engineering project.** Pick up to 20 files with Ctrl+click, in Windows' own dialog, in the page's
  file list (on a phone: press the 📄 icon) or from another device. They share one question and one project, so you can ask how a
  program and its dll files work together. The files must be of the same kind: machine code (Ghidra) or decompiled source.
- **Craft Anything for the worker.** When Craft Anything is installed, dsh and Claude workers can use 13 of its tools for
  reading finished programs. A filter only lets those tools through, and only for files in the project folder. On in new reverse
  engineering projects, off in all others; switch it under ⚙ → Kontrol → Craft Anything til workeren.
- **Asking for a new tip hides the previous one at once.** The planner tip card now shows "arbejder …" the moment you ask, so the old tip's send button can never send a stale tip.
- **Send the planner's tip to the worker in one tap.** The tip card now has a direct "Send planlæggerens tip til workeren" button and shows exactly what will be sent; "Rediger først" still drops it into the message box to edit.
- **The big activity card shows the worker's exact action.** The latest tool call — file and ± lines, or command — instead of a vague phrase like "Retter kode".
- **Skridt above Plan on the To-do tab.** The live step log comes first, the extracted plan below it.
- **To-do tab shows the current item first.** The task being worked on is now at the top instead of the bottom: the worker
  list and the plan put the active item first, then what is pending, then the finished ones, and the step log is reversed
  so the newest step is on top. A plain numbered plan keeps its order.
- **Report review in reverse engineering projects.** The report test proves that quoted code exists, not that the conclusion is
  right. When it passes, the review model now compares the report with the methods it names. Important findings go to the worker
  once, while it is still at it, and can become learned rules; minor ones are kept in the task's details. About 1-3 cents per
  report with DeepSeek. On in new projects that may use the cloud, off in projects that keep everything on the PC and in existing
  ones; switch it under ⚙ → Kontrol → Review af rapporter. Programs in machine code (Ghidra) are not covered.
- **Stricter report test in new reverse engineering projects:** a quote must come from the method the claim names. Fields and
  class lines may be quoted freely. The error says which method the code is really in.
- **Test review is on in new reverse engineering projects.** It only runs when the worker writes or changes a test; the reports
  themselves are still checked by `tests/check_report.py`. Projects that keep everything on the PC still send nothing.
- **Learned rules now come from the test reviews.** When the same kind of fault gets a model's tasks sent back at least three
  times, in at least two milestones, a rule against it is suggested. It may sharpen one of the fixed worker rules for that model.
  You still approve every rule, and it shows how many tasks were sent back before and after.
- **A task counts as sent back** also when the worker got the findings while it was still at it and fixed them.
- **The cheat guard settles clear cases itself.** A judge (the planner, or Claude when the planner is local) reads every flagged
  change; when it is sure, the change is approved or sent back without waiting for you. You are still asked when it is in doubt,
  when something looks serious, when a test was deleted or turned off, and after two send-backs of the same task. The decision is
  in the log (🛡) and in the task's details. Turn it off under ⚙ → Kontrol.
- **Fairer worker scores:** the judge now reads the whole stored summary (it was cut in the middle, and the worker got the
  blame), and it is told when nobody reviewed the work. Scores with and without a review are no longer averaged together.
- **The guard also checks commits the worker made itself.** They used to be taken for the user's own and were skipped.
- **The guard spots tests that are turned off** (`skip`, `@Disabled`, `assert True` ...) and knows more test file names
  (`app.test.ts`, `foo_test.go`, `FooTests.cs` ...).
- **No Dokumentation tab on the phone:** the files are too hard to read on a small screen. The computer still has it.
- **Low task header in the phone's Log:** the header of the open task, which stays on screen while you scroll, is now one line
  with id, title and 🧾 (details). A folded task still shows status, tool calls and model.
- **Planner context gauge on the phone:** the two gauges at the top are now WORKER and PLANNER context. PLANNER shows how much
  of its context window the planner used in its newest call. The GPU gauge is only on the computer now.
- **Swipe between the tabs on the phone:** left for the next tab, right for the previous one. Code blocks and tables that
  scroll sideways, text fields and the edges of the screen are left alone.
- **Simpler phone tabs:** 📋 To-do has its own tab, 🛠 Handlinger has the full width in Live, and the 💭 Overvejelser tab is
  gone. The computer still shows all three side by side.
- **The worker learns from its mistakes:** when the same weakness shows up in the reviews of at least two milestones, a short
  rule against it is suggested. Approve, change or reject it under **🎓 Lærte regler** on the Orchestrator tab. The rules
  belong to the model and follow it into every project. Each rule shows the model's average score before and after it.
  Turn it off under ⚙ → Kontrol → **Lærte regler**. The model test never uses them.
- **Ghidra and REA have their own mark:** in the Log and Live tabs a lookup in Ghidra shows as 🐉 `ghidra` decompile 0x…
  instead of a long `pwsh` line, and reading REA's overview as 🧬 `rea`. The status card says **Slår op i Ghidra** or
  **Læser REA's overblik**.
- **Reverse engineer a file on the phone:** when the page is open on another device, the reverse engineering sheet has
  **📱 Vælg fra telefonen** next to the PC's own files. The file is sent to the PC in pieces with a progress bar, continues
  after a short break in the connection, and is deleted again once the project has its own copy.
- **Roll back more than one milestone:** every milestone in the Plan tab has **⏪ Rul tilbage hertil**. The files go back to
  before that milestone, the ones after it leave the plan, and the chosen one runs again or is planned anew. Wishes built in
  the removed milestones wait for the planner again. Git history is kept, and so is a copy of the old plan.
- **Delete a project:** **🗑 Slet** in the project list removes a stopped project from the list, or also moves its folder to
  the Recycle Bin. The dialog shows the size and warns about work that is not committed or pushed.
- **Delete a task:** **🗑 Slet opgave** on a task that has not begun, also while the project runs.
- **The planner reads the newest part of the documents:** `HANDOVER.md` and `analyse.md` grow with every milestone, and only
  the start was sent along, so in a long project the planner saw old milestones and not the current state. It now gets the
  introduction, status, next steps and the five newest milestones, plus a list of what was left out.
- **The documentation step writes only what changed:** the milestone's own section, outdated general sections and the next
  steps. Before, the model rewrote all of `HANDOVER.md` each time.
- **Test review while the worker is still at it:** the test is reviewed the moment it passes, and the worker fixes the
  findings in the same session instead of starting again with an empty context. Findings about how documentation is tested
  are noted, but no longer send a task back.
- **Choose who reviews the tests:** ⚙ → Kontrol → **Hvem laver test-reviewet**: DeepSeek, NVIDIA or a local model. A local
  model also works with the cloud off. If NVIDIA is down, DeepSeek does it.
- **New work or repairs:** the Plan tab shows how the time was spent and marks repair milestones with 🔧. After two in a row
  the planner is told to move the goal forward, and the approval question warns if the next one is mostly repairs too.
- **API keys are kept out of tests** and of Claude as the worker. `ORCH_TEST_KEYS` lets a project's tests have named ones.
- **`check.py`:** checks syntax, the page's JavaScript and all tests, in parallel. `python check.py --install` runs it
  before every commit.
- **Fixes:** the push about the daily budget can be turned off; the logs of earlier attempts are kept when you answer a stuck
  task; `Test-Path` and `Select-String` alone as a test now fail when nothing is found; a stuck task no longer stops the run
  with a git error in projects that ignore `.orch`.

## What's new in 1.6

- **A nicer dashboard:** the reverse engineering sheet is split into sections (Programmet, Dit spørgsmål, Hvor projektet skal ligge, Modeller og regler, Værktøjer), its fields show a focus ring and the dropdowns a custom arrow, and the Dokumentation tab marks the open file with a blue edge and sets its date in a pill.
- **Ask the planner what to answer:** the question sheet has a button, **🧭 Spørg planlæggeren, hvad du skal svare**. The planner reads the question, the task, the log and the latest changes, explains what happened and recommends an answer, which is marked on its button. Anything you have typed in the answer field goes along. It never answers for you.
- **A typed answer to "Bestået uden ændringer" now reaches the worker.** Before, it counted as "try again" and the text was lost.
- **Claude as the worker (Opus or Haiku):** click Worker at the top, or use ⚙ → Worker, and Claude Code does every task on your subscription. No local model and no paid cloud worker is used; DeepSeek still does the reviews unless Cloud-worker is off. When the limit of the subscription is reached, the run waits until it opens again, and you can pick another worker meanwhile. If Claude Code is logged out, the page asks you to log in. Neither counts as a failed attempt. From the command line: `--worker claude`.
- **A score for the worker after each milestone:** the milestone's page in the Plan tab shows a short review and 1-10 per
  worker model, from attempts, failed tests, repeated calls and tool errors. Claude grades it (**⚙ → Karakter til
  workeren**: Claude, DeepSeek or off). An all-local project gets a calculated score, so nothing is sent out. The worker lists show each model's average over all projects.
- **Fixed rules for tests:** every worker is now told what a good test must do: a check that can fail for each
  requirement, real behaviour instead of words in a file, both sides of a limit, and one negative case.
- **Automatic speed test:** a checkbox under **⚡ Hvor hurtig er modellen nu?** tests all the free NVIDIA models every
  8 hours, so the speeds in the lists stay fresh. It waits while a model test runs.
- **Context size in the planner and worker lists:** each model shows how many tokens it can hold (64k, 256k, 1M).
  The lists in the reverse engineering sheet show the context size and the speed too.
- **Your own rules for a reverse engineering project:** the sheet has the field **Ekstra regler til workeren** and shows
  the worker's fixed rules, as on the Orchestrator tab.
- **Speed in the planner and worker lists:** the lists at the top show each model's tokens per second from its newest speed test, or that it did not answer.
- **The planner's output in the Plan tab:** while the planner works, its thoughts and answer are shown live under the overview.
- **Speak instead of typing:** every free text field has a 🎤 (reverse engineering, wishes, tips, standing instructions, extra worker rules, searches). It uses the browser's own speech recognition in Danish. Before, only the answer to a question had it.
- **Choose the planner and the worker for reverse engineering:** the sheet has the fields **Planlægger** and **Worker** (DeepSeek, Claude, NVIDIA or local). With "only the local model" ticked, only local models can be used.
- **Live output in the planner test:** the model test shows the planner's reasoning and answer as they come, like the worker test. A project run now does the same for Claude and local planners.
- **Clearer active tab:** the chosen main tab and the chosen group under ⚙ stand out as a raised blue key instead of a thin line.
- **Choose the working folder for reverse engineering:** the sheet has a field **Arbejdsmappe** with **📂 Browse** and suggestions from your other projects. Browse now also works away from the PC (phone, Tailscale), for the program as well: the page has its own file browser, where you can also create a new folder. Each analysis still gets its own subfolder, and the page shows where it will be. The last choice is remembered.
- **How fast is one model right now:** under ⚙ → Modeller og test, below the model test, pick one model and press **⚡ Test nu**. It shows tokens per second, the wait for the first word, whether that is faster or slower than usual, and the result per day. If the model does not answer, it says why.
- **Two projects at the same time from the web page:** press ▶ Start while another project runs, and choose **Kør samtidig** (run side by side) or pause the other one first. The page warns when both may use a local model or both use Claude as worker.
- **The top shows what Claude is doing:** with Claude as worker it says "Claude arbejder", what the newest step is and how long ago it started. Before, it said "Venter · Mellem to skridt" the whole time.
- **Choose the planner under ⚙:** DeepSeek, Claude (Opus, Sonnet or Haiku), NVIDIA or a local model. Before, it could only be chosen at the top while a project was running. The presets now also set the planner.
- **New Plan tab:** a tree of milestones and tasks on one side and a large info window on the other. It explains each milestone in plain words: how it went, why it was made, what each task gave, your wishes, the review, and time, attempts and price. Older milestones now show the same details as the current one. A search field finds a milestone or task, and on a phone the tree and the info window are shown one at a time.
- **Make a wish precise (💡 Ønske):** the button **✨ Gør ønsket mere præcist** sends your wish to the planner, which knows the project and writes it as a precise order. It also lists what it chose itself and what you should decide. You can change the text before you send it; nothing is sent until you do.
- **Dark scroll bars** on the whole page.

## What's new in 1.5

**New on the web page**

- **Reverse engineering (Orchestrator tab):** pick a program with Browse, write what you want to know, and the orchestrator sets up an analysis project. It unpacks installers and archives without installing them and picks the tool: ILSpy for C# and Unity, jadx for apk and jar, Ghidra for ordinary exe and dll files. Missing tools can be fetched from their official sources. The program itself is never started.
- **Dokumentation tab:** a file tree with the README, handover, wiki and other documentation of the project and the orchestrator, and a reader with working links.
- **Start a milestone over:** **↺ Start forfra** on the Plan tab runs the newest milestone again, with the files rolled back or kept as they are.
- **New Log tab:** each task is a card with its status colour, the time is shown once a minute, and the **Fejl** filter shows the number of warnings and errors. **⇕** folds all tasks, and a click on a long command shows all of it.
- **Bar for the other project:** when another project than the one you are looking at runs or waits for your answer, a bar says so. Click it to switch.
- **Orchestrator tab side by side:** the cards stand in two columns on a computer and three on a wide screen.
- **3D look** for the round gauges and the progress bar.
- **Model test queue:** each model shows whether it is being tested, waits for the graphics card or stands in the queue. The waiting time no longer counts towards the time cap.

**Fixes and speed (code review)**

- **A hanging test can no longer hold up the run:** at the timeout the test's child processes are stopped too, and what it printed so far is kept. The same goes for Claude Code as planner.
- **The plan file is safe in a crash:** it is written to a temporary file first and then swapped in.
- **The push "Ollama svarer ikke"** was sent with a priority that ntfy does not accept. It is now sent with a valid one.
- **æ, ø and å in the live view** no longer break when a letter is split between two pieces of the answer.
- **Lighter page:** it is compressed (about 100 KB instead of 350 KB), the plan is only sent when it has changed, and a long log is no longer read in full at every update.

**Planner, guard and model test**

- **Ask the planner for a tip:** the Tip sheet has a button to ask the planner for one concrete tip about the project, with an optional question. The answer comes with a short explanation and a suggested message to the worker, which you can send from the same sheet.
- **No more review-on-review milestones:** the planner is told to fix important review findings in the product first, as before. Findings that are only about tests, reports or documentation get at most one task, never a milestone of their own, and do not keep a project from finishing.
- **The guard helps a worker that goes round in circles:** after 3 identical tool calls in a row (or repeated text) the worker gets a fixed tip at once, and DeepSeek reviews what it is stuck on and sends a concrete tip into the running attempt. The loop stop waits for that tip and gives it 3 calls to work; twice the limit always stops. If the attempt is stopped anyway, the review goes into the next attempt. At most 2 reviews per attempt (`ORCH_LOOP_REVIEWS`, `0` = only the fixed tip). Not used in model tests.
- **Planner explains stuck tasks:** when a worker cannot solve a task, the planner first explains in plain words why, and recommends one way forward. You see this in the question and the phone push. If the planner does not answer, you are asked without a recommendation.
- **Cheat guard uses the chosen planner:** the review of a suspicious change is done by the planner you picked in the header. Claude is used only if that planner does not answer. Messages say which planner reviewed the change.
- **Cloud model pool (Orchestrator tab):** a list of cloud models (NVIDIA and DeepSeek) the orchestrator picks from per cloud task. It prefers the best model in the model test, free NVIDIA before paid DeepSeek when scores are equal, skips models that failed in the last 30 minutes, and uses slow models last. The list shows each model's score and state (klar, langsom, nede).
- **Model test measures speed correctly:** each worker result shows the average wait for the first answer and the pure writing speed (tok/s) separately, so a slow provider is easy to see. The time per task no longer includes DeepSeek's judging or waiting for the graphics card. Token counts for local models are right from the second task on; the old wrong figures are hidden, and other old figures are marked as old.
- **Stopped model tests are kept:** a test you stop, or that hits its time cap, is saved as "stoppet". It does not count in the average or replace a finished result.
- **Fewer false "ingen svar" warnings:** the watcher counts silence from the model's last output, not from the start of the task, and only while the worker runs.
- **Pool score:** the cloud model pool uses the newest result per task from the current test set and leaves out tests that were stopped or where the model was down. A project's model pool and extra rules no longer reach the model test.
- **Model test log is fixed:** the small log under the live window shows the newest 10 lines in a fixed box with nothing to scroll. On phones the box is 300 px high.
- **Model test releases the model:** when a local test is done or stopped, the model is unloaded from Ollama's memory, so the GPU is free for the next job. Stop now also unloads at once, instead of waiting for the running call.
- **Stale cloud proxies are closed:** when the cloud model changes, the previous proxy is shut down first, so no old port stays open until the process ends.
- **docs_sync no longer skips commits:** the commit list is read once at the start of each run, so a commit made during a run is not marked as documented without being documented.
- **Model test live window:** while the model reads a long prompt, the window shows the end of the previous case first, then a separator and the new case, with a waiting label.
- **Model test live output:** the model's output and reasoning are shown in a large window during a test, without any command to run.
- **Fix:** the planner name dictionary no longer clashes with the live-view label.

Rollback to 1.4: `git checkout Version_1.4`.

## What's new in 1.4

- **Orchestrator tab** in the top bar, next to Plan. It shows how the run works and lets you change the most used settings without opening ⚙:
  - **Extra rules for the worker:** your own text, added last to every worker prompt. Used from the next attempt after you save. Empty text removes the rules.
  - **The worker's fixed rules** as they are written in the code.
  - **The prompt of each worker attempt.** Every attempt starts with a new, empty context, so each one is listed with its worker, model and context size. A model change since the last attempt is marked "model skiftet".
  - **Run and budget:** worker timeout and the daily DeepSeek budget.
  - **Review and cloud:** milestone review, test review, the maximum number of cloud tasks per milestone, the cloud worker (On, Off, Cloud only), cloud thinking and Claude as worker after failures.
- **Planner and worker in the header** are now the place to switch model. The matching rows are removed from ⚙, which keeps the settings that the header does not cover.
- **Log tab:** the task-details panel fills the height of the visible log and scrolls inside itself.
- **Worker context file:** each attempt writes `<task>-<attempt>.context.json` next to its prompt, with the worker, model, context size and whether the model changed.
- **Internal:** the worker rules moved from `orchestrator.py` to `orch_common.py`, so the web page can show them.

Rollback to 1.3: `git checkout Version_1.3`.

## What's new in 1.3

- **Feature wishes (ønsker):** send a wish for a new function to the planner from the web page. It is taken into the next milestone, with a test and documentation.
- **Loop stop:** the worker stops after 8 identical tool calls in a row, and the attempt counts as failed. Set `ORCH_LOOP_ABORT` to change the limit (`0` = never).
- **Commit guard:** the cheat guard and the test review look only at what is committed now, not at earlier commits made outside the orchestrator.
- **Claude worker sessions:** the Claude escalation worker saves its session and writes the session id to the log, so it can be reopened with `claude --resume`.
- **Claude Code without API key:** Claude Code (worker, planner and analysis) runs without `ANTHROPIC_API_KEY`, so it uses the Claude subscription and not the API account.
- **Tasks split into smaller tasks** show as "delt op" (↳, grey stripes) instead of as failed.
- **Worker speed:** the worker button in the header shows the worker's tokens per second. Cloud workers get real figures from the live proxy, and speed is shown only after 3 seconds of generation.
- **Model test, worker set v2 (W4–W6):** hidden tests, code quality (DeepSeek judge), files and tool calls count in the score. Earlier results are shown as v1, and the suite selector switches between them.
- **Model test leaderboard:** a ↻ button queues a full retest of that model. Hover over a result badge for visible/hidden tests, the watcher, time, tokens per second, price and score.
- **Test commands:** prose mixed into a task's test command is stripped, so only the real commands run. A bare file path no longer opens the file in Notepad.
- **Speed and model tests** now start with the console Python.

Rollback to 1.2: `git checkout Version_1.2`.

## What's new in 1.2

- **Header gauges:** five round gauges at the top: context, VRAM, RAM (with the part of the model that did not fit in VRAM), GPU load and GPU temperature. Each ring runs green, then yellow, then red along its length, like a real gauge. Hover for details.
- **Planner → Worker in the header**, next to the project name. Click either one to pick another planner or worker; the choice is saved now and used from the next task.
- **Automatic fallback:** if the NVIDIA worker is down (DEGRADED, 504, two failed starts), the run switches to DeepSeek and sends a push.
- **Claude Code as worker by escalation** after a set number of failed attempts (⚙ → "Claude som worker efter fejl"). Runs on the Claude subscription.
- **Claude Code as planner** and for "Send til Claude for analyse", with a choice of Opus, Sonnet or Haiku.
- **⚙ in groups** (Kørsel, Modeller og test, System), a **comparison table** of model test results and a **"Brug de bedste"** button.
- **Speed test** (tokens per second) on the web page, and a **model queue** for running several model tests in a row.
- **Plan tab:** compact milestone row, key figures on one row, a timeline over all milestones.
- **Log, Live and Overvejelser tabs** restyled: coloured tool chips, quiet JSON, thinking rounds as cards with a preview.
- **Emergency stop** now ignores an accidental double tap; the second press must come 1–5 seconds after the first.
- **Fixes:** the page showed "ingen forbindelse" when a task ran as Claude Code; the planner test hung on slow NVIDIA endpoints (5-minute timeout); the outside-sandbox test was run twice per task (now reused when nothing changed).

## What's new in 1.1

- **NVIDIA NIM** can be used as cloud worker (MiniMax M3.1 Flash, GLM 5.3 Flash, Nemotron 3.5 Super, Nemotron 3 Ultra and more) and as planner. DeepSeek can still be chosen.
- **Model test:** more NVIDIA models. Every entry is labelled "planlægger" or "worker". Workers show tokens per second.
- **Watcher in the model test:** warns (never stops the test) after 3 minutes without output, and on error lines in the log. A short DeepSeek explanation is added, and the warning is pushed to the phone.
- **Emergency stop** button on the web page (press twice). The current task is not finished.
- **Test result in the status card:** "Test bestod" or "Test fejlede" for 15 seconds after a sandbox-less test.
- **Separate speed test** (`speed_test.py`) that measures tokens per second for each model.
- **Tool name fix:** the worker harness calls its shell tool `pwsh`. The live proxy renames `shell`, `bash` and `powershell` to `pwsh`.
- **Phone layout:** To-do and Handlinger side by side in Live, Overvejelser in its own tab.
- **Fixes:** NVIDIA planner has a 5-minute timeout, tolerant JSON parsing, and reads a reply wrapped in one extra object.

Rollback to 1.0: `git checkout Version_1.0`.

## 1.0

- First release: milestones, tasks, tests as judge, git commits, web page, phone push via ntfy, DeepSeek and local Ollama workers.
