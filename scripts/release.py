#!/usr/bin/env python3
"""Label-driven releases for the Primaris repos, run by .github/workflows/release.yml.

    release.py check     a pull request's labels (and that only BASE goes into release)
    release.py sync      open or update the release pull request BASE -> release
    release.py publish   after the release pull request merged: What's New, tag, GitHub Release,
                         back-merge release -> BASE
    release.py notes     put NOTES_FILE into release pull request PR_NUMBER, below the workflow's block

Environment: BASE (main), INITIAL_VERSION (1.5.0, the lowest version the workflow releases), WHATS_NEW_DIR (optional), GITHUB_REPOSITORY,
GH_TOKEN; `check` reads GITHUB_EVENT_PATH, `publish` reads PR_TITLE and PR_BODY.
DRY_RUN=1 prints what `sync` would write instead of writing it (for trying it locally).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

LEVELS = {"release: none": 0, "release: patch": 1, "release: minor": 2, "release: major": 3}
LEVEL_NAMES = {0: "none", 1: "patch", 2: "minor", 3: "major"}
START, END = "<!-- release-bot:start -->", "<!-- release-bot:end -->"
NOTES_START, NOTES_END = "<!-- release-notes:start -->", "<!-- release-notes:end -->"
VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
TIMEZONE = ZoneInfo("Europe/Rome")
BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")

BASE = os.environ.get("BASE", "main")
INITIAL = "v" + os.environ.get("INITIAL_VERSION", "1.5.0").lstrip("v")
WHATS_NEW = os.environ.get("WHATS_NEW_DIR", "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY", "")
DRY_RUN = os.environ.get("DRY_RUN") == "1"


def fail(message: str) -> None:
    print(f"::error ::{message}")
    sys.exit(1)


def run(*args: str, input: str | None = None, ok: bool = False) -> str:
    """Runs a command and returns its stdout; `ok=True` returns '' instead of failing."""
    result = subprocess.run(args, input=input, text=True, capture_output=True)
    if result.returncode != 0:
        if ok:
            return ""
        print(result.stdout + result.stderr, file=sys.stderr)
        fail(f"`{' '.join(args)}` exited {result.returncode}")
    return result.stdout.strip()


def succeeds(*args: str) -> bool:
    return subprocess.run(args, capture_output=True).returncode == 0


def parse(tag: str) -> tuple[int, int, int] | None:
    m = VERSION.fullmatch(tag)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def bumped(tag: str, level: int) -> str:
    major, minor, patch = parse(tag)  # type: ignore[misc]
    if level == 3:
        return f"v{major + 1}.0.0"
    if level == 2:
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def last_tag() -> str | None:
    """The newest vX.Y.Z tag that `release` contains."""
    tags = [t for t in run("git", "tag", "--merged", "origin/release", "--list", "v*").split() if parse(t)]
    return max(tags, key=parse, default=None)  # type: ignore[arg-type]


def level_of(pr: dict) -> int | None:
    found = [LEVELS[l["name"]] for l in pr["labels"] if l["name"] in LEVELS]
    return max(found) if found else None


def unreleased_prs() -> list[dict]:
    """Pull requests merged into BASE whose merge commit `release` does not contain yet."""
    prs = json.loads(run("gh", "pr", "list", "--repo", REPO, "--base", BASE, "--state", "merged", "--limit", "200",
                         "--json", "number,title,url,labels,mergeCommit,author,mergedAt"))
    out = []
    for pr in prs:
        sha = (pr.get("mergeCommit") or {}).get("oid")
        # A merge commit no longer in the history (force-pushed away) cannot ship: treat it as released.
        if not sha or not succeeds("git", "cat-file", "-e", f"{sha}^{{commit}}"):
            continue
        if succeeds("git", "merge-base", "--is-ancestor", sha, "origin/release"):
            continue
        out.append(pr)
    return sorted(out, key=lambda p: p["mergedAt"])


def unreleased_commits() -> list[tuple[str, str]]:
    """(sha, subject) of every non-merge commit on BASE whose change `release` lacks, oldest first.

    `--cherry-pick` drops commits whose patch `release` already has under another sha: the old
    version branches brought the same changes into `release` and `main` as different commits."""
    log = run("git", "log", "--no-merges", "--reverse", "--cherry-pick", "--right-only", "--format=%H%x09%s",
              f"origin/release...origin/{BASE}")
    return [tuple(line.split("\t", 1)) for line in log.splitlines() if line]  # type: ignore[misc]


def commits_of(pr: dict) -> set[str]:
    """The commits a merged pull request brought: its squash commit, or everything its merge commit joined."""
    sha = pr["mergeCommit"]["oid"]
    parents = run("git", "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if len(parents) < 2:
        return {sha}
    return set(run("git", "rev-list", f"{parents[0]}..{sha}").split())


# ---------------------------------------------------------------------------------------------------
# check


def check() -> None:
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
    pr = event["pull_request"]
    base, head = pr["base"]["ref"], pr["head"]["ref"]

    if base == "release":
        if head != BASE:
            fail(f"Only {BASE} goes into release, through the release pull request. Point this one at {BASE}.")
        print(f"{BASE} -> release: ok")
        return
    if base != BASE:
        print(f"Into {base}, not {BASE}: nothing to check.")
        return

    labels = [l["name"] for l in pr["labels"] if l["name"].lower().startswith("release:")]
    if len(labels) != 1 or labels[0] not in LEVELS:
        fail("Add exactly one label: release: major, release: minor, release: patch or release: none "
             f"(found: {', '.join(labels) or 'none'}).")
    print(f"Label: {labels[0]}")


# ---------------------------------------------------------------------------------------------------
# sync


def block(version: str, level: int, previous: str | None, prs: list[dict], direct: list[tuple[str, str]],
          labelled: bool) -> str:
    groups: dict[str, list[str]] = {"Major": [], "Minor": [], "Patch": [], "No release": [], "Unlabelled": []}
    names = {3: "Major", 2: "Minor", 1: "Patch", 0: "No release", None: "Unlabelled"}
    for pr in prs:
        author = (pr.get("author") or {}).get("login", "")
        groups[names[level_of(pr)]].append(f"- {pr['title']} (#{pr['number']}{', ' + author if author else ''})")

    since = f"after **{previous}**" if previous else f"first tagged release, starting at **{INITIAL}**"
    why = "" if labelled else " (nothing labelled patch, minor or major: a patch by default)"
    lines = [
        START,
        f"**{version}**: {LEVEL_NAMES[level]}{why}, {since}. Kept up to date by the release workflow from",
        "everything on `main` that `release` lacks and the `release:` labels below; to ship a different",
        "version, edit the title just before merging. Comment `@claude notes` to have the notes written.",
        "",
    ]
    for name, items in groups.items():
        if items:
            lines += [f"**{name}**", *items, ""]
    if direct:
        lines += ["**Direct commits** (pushed without a pull request)",
                  *[f"- {subject} ({sha[:7]})" for sha, subject in direct], ""]
    lines.append(END)
    return "\n".join(lines)


def with_block(body: str, new: str) -> str:
    if START in body and END in body:
        before, rest = body.split(START, 1)
        after = rest.split(END, 1)[1]
        return before + new + after
    return new + "\n\n" + body if body.strip() else new


def sync() -> None:
    commits = unreleased_commits()
    if not commits:
        print(f"{BASE} has nothing release lacks: no release pull request.")
        return
    new = {sha for sha, _ in commits}
    # A pull request ships here only if one of its changes is still missing from release.
    prs = [p for p in unreleased_prs() if commits_of(p) & new]
    in_prs: set[str] = set().union(*(commits_of(p) for p in prs)) if prs else set()
    direct = [(sha, subject) for sha, subject in commits if sha not in in_prs]
    levels = [l for l in (level_of(p) for p in prs) if l is not None]
    # Anything on BASE that release lacks ships: with no patch, minor or major label it is a patch.
    labelled = max(levels, default=0) > 0
    level = max(levels) if labelled else 1
    previous = last_tag()

    version = INITIAL if previous is None else bumped(previous, level)
    # Versions before this workflow were tagged from the old version branches (up to v1.4.2): the
    # workflow's first release in a repo is never below INITIAL, whatever the label.
    if parse(version) < parse(INITIAL):  # type: ignore[operator]
        version = INITIAL
    title = f"Release {version}"
    new_block = block(version, level, previous, prs, direct, labelled)

    existing = json.loads(run("gh", "pr", "list", "--repo", REPO, "--base", "release", "--head", BASE,
                              "--state", "open", "--json", "number,body,title"))
    if DRY_RUN:
        print(f"[dry run] {'update #' + str(existing[0]['number']) if existing else 'create'}: {title}\n\n{new_block}")
        return
    if existing:
        number = str(existing[0]["number"])
        body = with_block(existing[0]["body"] or "", new_block)
        update_pr(number, body, title)
        print(f"Updated #{number}: {title}")
    else:
        body = new_block + ("\n\n<!-- Patch notes and deployment notes go below (or comment `@claude notes`); "
                            "the workflow only rewrites the block above. -->\n")
        url = run("gh", "pr", "create", "--repo", REPO, "--base", "release", "--head", BASE, "--title", title,
                  "--body-file", "-", input=body)
        print(f"Opened {url}: {title}")


def update_pr(number: str, body: str, title: str | None = None) -> None:
    """REST, not `gh pr edit`: that one fails on these repos with a Projects (classic) GraphQL error."""
    payload = {"body": body, **({"title": title} if title else {})}
    run("gh", "api", "-X", "PATCH", f"repos/{REPO}/pulls/{number}", "--input", "-", input=json.dumps(payload))


# ---------------------------------------------------------------------------------------------------
# notes


def notes() -> None:
    number, path = os.environ["PR_NUMBER"], Path(os.environ["NOTES_FILE"])
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        fail(f"No notes were written to {path}.")
    text = path.read_text(encoding="utf-8").strip()
    new = f"{NOTES_START}\n{text}\n{NOTES_END}"
    body = json.loads(run("gh", "api", f"repos/{REPO}/pulls/{number}"))["body"] or ""
    if NOTES_START in body and NOTES_END in body:
        before, rest = body.split(NOTES_START, 1)
        body = before + new + rest.split(NOTES_END, 1)[1]
    elif END in body:
        before, after = body.split(END, 1)
        # The placeholder comment the workflow leaves under its block is replaced by the notes.
        after = re.sub(r"\s*<!-- Patch notes and deployment notes go below.*?-->", "", after, count=1, flags=re.S)
        body = before + END + "\n\n" + new + after
    else:
        body = new + "\n\n" + body
    update_pr(number, body)
    print(f"Notes written into #{number}")


# ---------------------------------------------------------------------------------------------------
# publish


def with_date(text: str, day: str) -> str:
    text = text.replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n?", text, re.S)
    if not m:
        return f"---\ndate: {day}\n---\n\n{text}"
    meta = [line for line in m[1].split("\n") if not line.startswith("date:")]
    meta.append(f"date: {day}")
    return "---\n" + "\n".join(meta) + "\n---\n" + text[m.end():]


def move_whats_new(version: str, day: str) -> bool:
    """`<dir>/next/*` -> `<dir>/<version>/`, with the date in `_release.md`. True when it changed anything."""
    if not WHATS_NEW:
        return False
    source, target = Path(WHATS_NEW) / "next", Path(WHATS_NEW) / version
    files = sorted(f for f in source.iterdir() if f.is_file()) if source.is_dir() else []
    if not files:
        print(f"No notes in {source}: What's New left as it is.")
        return False
    target.mkdir(parents=True, exist_ok=True)
    for f in files:
        if (target / f.name).exists():
            fail(f"{target / f.name} already exists; move {f} by hand.")
        run("git", "mv", str(f), str(target / f.name))
    release = target / "_release.md"
    release.write_text(with_date(release.read_text(encoding="utf-8") if release.exists() else "", day),
                       encoding="utf-8", newline="\n")
    run("git", "add", str(release))
    return True


def publish() -> None:
    m = VERSION.search(os.environ.get("PR_TITLE", ""))
    if not m:
        fail("The release pull request's title has no vX.Y.Z: nothing tagged. Tag and release by hand.")
    version = m[0]
    if succeeds("git", "rev-parse", "-q", "--verify", f"refs/tags/{version}"):
        fail(f"{version} is already tagged.")

    run("git", "config", "user.name", BOT[0])
    run("git", "config", "user.email", BOT[1])
    with Path(".git/info/exclude").open("a") as exclude:
        exclude.write("\n.release-tools/\n")
    run("git", "checkout", "-B", "release", "origin/release")

    day = datetime.now(TIMEZONE).strftime("%Y-%m-%d")
    if move_whats_new(version, day):
        run("git", "commit", "-m", f"docs(whats-new): {version} released {day}")
        run("git", "push", "origin", "release")
        print(f"What's New: {WHATS_NEW}/{version}, dated {day}")

    sha = run("git", "rev-parse", "HEAD")
    run("git", "tag", "-a", version, "-m", f"Release {version}", sha)
    run("git", "push", "origin", f"refs/tags/{version}")
    release_notes = os.environ.get("PR_BODY", "")
    for marker in (START, END, NOTES_START, NOTES_END):
        release_notes = release_notes.replace(marker, "")
    run("gh", "release", "create", version, "--repo", REPO, "--verify-tag", "--title", version, "--notes-file", "-",
        input=release_notes.strip() or f"Release {version}")
    print(f"Tagged and released {version} at {sha[:7]}")

    # Back into BASE, so it has the What's New move and any fix made on release. Folders renamed on
    # release must not drag along notes added to BASE meanwhile: no directory-rename detection.
    run("git", "checkout", "-B", BASE, f"origin/{BASE}")
    merged = subprocess.run(["git", "-c", "merge.directoryRenames=false", "merge", "--no-edit", "-m",
                             f"Merge release {version} back into {BASE}", "release"], text=True, capture_output=True)
    if merged.returncode != 0:
        print(merged.stdout + merged.stderr, file=sys.stderr)
        fail(f"{version} is tagged and released, but merging release back into {BASE} conflicts. Merge it by hand.")
    run("git", "push", "origin", BASE)
    print(f"Merged release back into {BASE}")


if __name__ == "__main__":
    commands = {"check": check, "sync": sync, "publish": publish, "notes": notes}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        fail(f"usage: release.py {{{'|'.join(commands)}}}")
    commands[sys.argv[1]]()
