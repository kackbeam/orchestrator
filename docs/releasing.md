# How to make a release

Follow this when the user asks for a new release ("lav en ny release"). That request is the yes to commit, tag, push and publish.
A release is a heading in `CHANGELOG.md`, an annotated git tag and a GitHub release. No code holds the version number, nothing is built, and no files are attached.

## Names

- Version: one up from the newest (1.9 → 1.10), unless the user names another.
- Tag: `Version_1.9`. Title of the GitHub release: `Version 1.9 — What's new`. Heading in the changelog: `## What's new in 1.9`.

## Steps

1. **Check.** `git status --short` is empty, `git fetch --tags`, and main is level with `origin/main`. `gh release list -L 3` shows the newest version.
2. **Test.** Run `python check.py` (about 75 s). The commit hook does not do it for you here: it skips the tests when only `.md` files change.
3. **Changelog.** Read all of "Unreleased" and correct what is no longer true. Rename `## Unreleased` to `## What's new in x.y`, and put temporary
   things last. Do not add an empty "Unreleased": the next user-visible change makes a new one at the top.
4. **Commit** only `CHANGELOG.md`, with the message `Version x.y: <the biggest news, in Danish>` and the usual last line.
5. **Tag** with `git tag -a Version_x.y -F <file>`: "Version x.y", an empty line, and 3-5 short points in Danish.
6. **Push** both: `git push origin main Version_x.y`. Never with force.
7. **Release notes**, in English, in a file outside the repo:
   - A short changelog section (as 1.8): the section as it is.
   - A long one (as 1.7 and 1.9): the biggest news, also new, important fixes and good to know, one line for each, and last
     `Everything is in [CHANGELOG.md](https://github.com/kackbeam/orchestrator/blob/Version_x.y/CHANGELOG.md).`
   - Name what is on by default and costs something, and what is temporary. No personal data: the repo is public.
8. **Publish:** `gh release create Version_x.y --verify-tag --latest --title "Version x.y — What's new" --notes-file <file>`
9. **Check that it is out:** `gh release list -L 2` shows it as Latest, and `git rev-parse Version_x.y^{commit}` is the version commit.

README and wiki need nothing: `docs_sync.py` has kept them up to date with every commit. The web page needs no restart.

## If something goes wrong

- Wrong text in the notes: `gh release edit Version_x.y --notes-file <file>`.
- A bug found after the release: fix it on main and make a new version. Do not move or delete a published tag without asking the user.
