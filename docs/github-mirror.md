# GitHub mirror sync

GitLab (`origin`) is the system of record. GitHub (`github`) is a public mirror with its own
squashed history: each sync is one commit whose tree is exactly GitLab `main`'s tree and whose
parent is the previous GitHub `main`. GitLab history never reaches GitHub, because early commits
carried private trading data.

**Never push `main` to the `github` remote.** GitHub rejects it (unrelated histories), and a force
push would publish every pre-cleanup commit.

## When

After a change merges to GitLab `main` and its pipeline is green. A GitHub push runs the public
Actions: CI, Docs (GitHub Pages), SLSA Provenance and Publish Docker, which rebuilds and pushes
`pkumaschow/cryptotrader:latest` to Docker Hub.

## How

```bash
scripts/sync-github.sh                # dry run: builds the commit, runs every check, shows the delta
scripts/sync-github.sh --push         # publish
scripts/sync-github.sh --push -m "Sync with main: <summary>"   # own message
```

The default message lists the GitLab `main` commit subjects since the last sync, oldest first.

## What the script refuses

| Check | Why |
|---|---|
| GitHub's tree must appear in GitLab `main` history | Otherwise GitHub holds a change GitLab lacks, and the sync would erase it. Bring that change into GitLab first. |
| No private path tracked on GitLab `main` (`.env`, `*.db`, reconciliation baselines, `deploy/inventory.ini`, `docs/strategy-analysis*`, keys) | These are gitignored. If one is ever committed, it must not be published. `*.example` templates pass. |
| Trivy secret scan of every file the sync adds or changes | A token in the delta stops the push. Trivy runs from inside the scan dir, so a containerised wrapper that mounts only `$PWD` works. |

After `--push` it confirms with `git ls-remote` that GitHub `main` is the new commit, then
re-fetches and checks that GitHub's tree equals GitLab `main`'s. A rerun reports
`already in sync`.

## Afterwards

Check that the GitHub Actions runs on the new commit pass:

```bash
gh run list -R pkumaschow/cryptotrader -b main -L 4
```
