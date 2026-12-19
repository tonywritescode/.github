#!/usr/bin/env python3
"""Collect a pull request's diff for the Grok review, however large the PR is.

  grok_pr_review_diff.py --repo R --pr N --base-sha SHA --head-sha SHA --out-dir DIR
      Write DIR/pr.diff (the whole diff) and DIR/pr-prompt.diff (cut to fit the prompt).

`gh pr diff` is asked first. GitHub refuses it for large PRs (HTTP 406 too_large,
over 20,000 lines), so when it fails the diff is made with git instead: GitHub names
the merge base, and only that commit and the head are fetched, without history, into
a temporary repository. The job has no checkout of the caller's repository, and
this needs none.

git gets its credentials from gh (GH_TOKEN), so no token is put in a URL, on a
command line or in a file.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROMPT_LIMIT = 180_000
TRUNCATED = "\n\n…[diff truncated for model prompt]…\n"
TIMEOUT = 300  # seconds for one command; the job has 20 minutes

# gh answers git's credential requests; the empty helper drops any configured one.
CREDENTIALS = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")
# What GitHub's own diff looks like, whatever the runner's git config says.
DIFF_FORMAT = ("--no-color", "--no-ext-diff", "--no-textconv", "--find-renames",
               "--unified=3", "--src-prefix=a/", "--dst-prefix=b/")


class DiffError(Exception):
    """A command failed; the message says which and why."""


def run(what: str, *cmd: str, cwd: Path, stdout=subprocess.PIPE) -> str:
    """Run a command, returning its output unless stdout sends that to a file."""
    # A GIT_DIR or similar from the caller would point git at another repository.
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=stdout, stderr=subprocess.PIPE, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise DiffError(f"{what} timed out after {TIMEOUT}s") from None
    except OSError as exc:
        raise DiffError(f"{what} could not run: {exc.strerror}") from None
    if proc.returncode != 0:
        # One line, because a workflow ::error:: holds only one.
        detail = " ".join(proc.stderr.decode(errors="replace").split())
        raise DiffError(f"{what} failed (exit {proc.returncode}): {detail}")
    return (proc.stdout or b"").decode(errors="replace")


def gh_diff(repo: str, pr: int, out: Path) -> None:
    with out.open("wb") as f:
        run("gh pr diff", "gh", "pr", "diff", str(pr), "--repo", repo, cwd=out.parent, stdout=f)


def git_diff(repo: str, base: str, head: str, out: Path) -> None:
    """The same diff GitHub shows: from the merge base of base and head, to head."""
    merge_base = run("merge base lookup", "gh", "api", f"repos/{repo}/compare/{base}...{head}",
                     "--jq", ".merge_base_commit.sha", cwd=out.parent).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", merge_base):
        raise DiffError("merge base lookup returned no commit")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    with tempfile.TemporaryDirectory(prefix="pr-diff-", dir=out.parent) as tmp:
        work = Path(tmp)
        run("git init", "git", "init", "--quiet", "--bare", ".", cwd=work)
        run("git fetch", "git", *CREDENTIALS, "fetch", "--quiet", "--no-tags", "--depth=1",
            f"{server}/{repo}.git", merge_base, head, cwd=work)
        with out.open("wb") as f:
            run("git diff", "git", "diff", *DIFF_FORMAT, merge_base, head, cwd=work, stdout=f)


def collect(repo: str, pr: int, base: str, head: str, out: Path) -> None:
    """Write the diff to out. On failure out does not exist, so nothing reviews half a diff."""
    out.unlink(missing_ok=True)
    part = out.with_name(out.name + ".part")
    try:
        try:
            gh_diff(repo, pr, part)
        except DiffError as exc:
            print(f"::notice::{exc}. Making the diff with git instead.", flush=True)
            git_diff(repo, base, head, part)
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)


def write_prompt(diff: Path, out: Path) -> None:
    raw = diff.read_text(encoding="utf-8", errors="replace")
    text = raw if len(raw) <= PROMPT_LIMIT else raw[:PROMPT_LIMIT] + TRUNCATED
    out.write_text(text, encoding="utf-8")
    print(f"diff_bytes={len(raw)} prompt_bytes={len(text)}")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True)
    p.add_argument("--pr", required=True, type=int)
    p.add_argument("--base-sha", required=True)
    p.add_argument("--head-sha", required=True)
    p.add_argument("--out-dir", required=True, type=Path)
    args = p.parse_args()
    out_dir = args.out_dir.resolve()
    try:
        collect(args.repo, args.pr, args.base_sha, args.head_sha, out_dir / "pr.diff")
    except DiffError as exc:
        print(f"::error::Could not collect the PR diff with gh or git: {exc}")
        return 1
    write_prompt(out_dir / "pr.diff", out_dir / "pr-prompt.diff")
    return 0


if __name__ == "__main__":
    sys.exit(main())
