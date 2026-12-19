# Changelog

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
