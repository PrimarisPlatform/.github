# Release workflow

`release.yml` here is a reusable workflow every Primaris app repo calls. Each repo has its own
version, as `vX.Y.Z` git tags. Versions up to v1.4.2 were tagged from the old version branches
(each tag points at the branch's last commit); the workflow's first release in every repo is
**v1.5.0**, whatever the label, and it bumps normally from there.

## How a change ships

1. A pull request goes into `main` with exactly one label:
   - `release: major` (breaking), `release: minor` (a feature), `release: patch` (a fix),
   - `release: none` (docs, chores: ships with the next release, bumps nothing).

   The **labels** check fails without one. A pull request into `release` from anything but `main`
   fails it too: `release` only takes the release pull request.
2. After every push to `main` (a merge, or a commit pushed straight to it) and when a merged pull
   request's label changes, the workflow opens or updates **one** pull request `main` → `release`
   whenever `main` has a change `release` lacks. It is titled `Release vX.Y.Z`: the last tag bumped by
   the highest label among the pull requests `release` does not have yet, or a **patch** when none is
   labelled patch, minor or major. Commits pushed without a pull request are listed as "Direct
   commits". A change `release` already has under another commit (cherry-picked, or brought in by the
   old version branches) does not count. Its body has a block the
   workflow rewrites (the list of pull requests); everything below it, such as patch notes and
   deployment notes, is left alone. To ship a different number, edit the title just before merging.
3. **Notes on demand:** a member comments `@claude notes` on the release pull request. Claude Code
   (Sonnet, read-only tools) reads what ships and writes the patch and deployment notes into their own
   block (`release-notes` markers) under the workflow's block, replacing the previous notes. The
   comment gets 👀 while it runs, then 🚀 or 😕. Comment again after more merges to refresh them.
4. Merging it:
   - in the hub, moves `content/whats-new/next/*` to `content/whats-new/vX.Y.Z/` and dates
     `_release.md` (Europe/Rome), committed on `release`;
   - tags `vX.Y.Z` and creates the GitHub Release, with the pull request's body as notes;
   - merges `release` back into `main`.

   Deploying stays a click in Coolify. In the hub, wait for the workflow to finish first, so the
   deployed What's New has its date.

## Adopting it in a repo

`.github/workflows/release.yml`:

```yaml
name: Release
on:
  pull_request:
    types: [opened, reopened, edited, synchronize, labeled, unlabeled, closed]
    branches: [main, release]
  push:
    branches: [main]
  issue_comment:
    types: [created]
  workflow_dispatch:
permissions:
  contents: write
  pull-requests: write
  issues: write
jobs:
  release:
    uses: PrimarisPlatform/.github/.github/workflows/release.yml@main
    secrets: inherit

    # with:
    #   whats-new-dir: content/whats-new   # the hub only
```

The repo also needs:

- the four `release:` labels;
- **Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve
  pull requests**, or the release pull request cannot be opened.
- For `@claude notes`: an `ANTHROPIC_API_KEY` **repository** secret (Settings → Secrets and variables
  → Actions; on GitHub Free, organization secrets don't reach private repos). Set it in every repo,
  e.g. `gh secret set ANTHROPIC_API_KEY -R PrimarisPlatform/<repo> < key.txt`. Each
  `@claude notes` is one billed Claude Code run; nothing else calls the API.

Inputs: `base` (default `main`), `initial-version` (default `1.5.0`: the lowest version released), `whats-new-dir` (default
empty). The logic is `scripts/release.py`; `python3 scripts/release.py sync` with `DRY_RUN=1`,
`GITHUB_REPOSITORY` and `BASE` set, run inside a clone, prints what it would write.

## Limits

- The release pull request is opened with the workflow's own token, so it does not start other
  workflows (CI) on its own. None of the repos runs CI on pull requests today; if one starts to, give
  the workflow a GitHub App token instead.
- Only the newest 200 merged pull requests into `main` are looked at, plenty between two releases.
- A back-merge that conflicts fails the job after tagging: merge `release` into `main` by hand.
