#!/usr/bin/env python3
"""Skip a Grok review when the PR's own changes are the same as the last review's.

A PR is pushed again for many reasons that do not change its own code: merging the
base branch back in (branches must be up to date), an empty commit, a rebase. Each
push re-ran the full review. This compares a fingerprint of the PR's own changes
with the one the previous review recorded, and reuses that review's result when
they match.

  grok_pr_review_reuse.py fingerprint --diff FILE --model M
      Print the fingerprint.

  grok_pr_review_reuse.py decide --diff FILE --model M --repo R --pr N
      --branch HEAD_REF --run-id ID --out-dir DIR
      Write fingerprint=..., reuse=true|false, prior_bugs=N, prior_run=URL to
      $GITHUB_OUTPUT, and DIR/result-seed.json for record.

  grok_pr_review_reuse.py record --seed FILE --review FILE --out FILE
      Write the result artifact this run leaves for the next one.

Re-running the check (run attempt 2 or later) always asks Grok again.

Trust: the earlier result is read from the artifact of an earlier run of the *same
workflow* (same workflow_id as this run), never from PR comments. As an org
required workflow that file comes from tonywritescode/.github, so a PR cannot
add or alter it. Any lookup problem means a fresh review.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import urllib.parse
import zipfile

ARTIFACT = "grok-review-result"
FINGERPRINT_VERSION = "2"


def fingerprint(diff_text: str, model: str) -> str:
    """sha256 over the PR's own changes and where they sit, ignoring line numbers.

    Keeps file headers, every added, removed and context line, and the function
    text after each hunk header, in order. Drops only what a base merge shifts
    without changing the PR: `index` lines (blob ids) and the hunk line numbers.
    Context stays in, so moving an added line to another place (say into an auth
    check) is a new fingerprint, and a base change right next to the PR's lines
    gets a fresh review too.
    """
    h = hashlib.sha256()
    h.update(f"v{FINGERPRINT_VERSION}\0model={model}\0".encode())
    kept = ("diff --git ", "+", "-", " ", "\\", "new file mode", "deleted file mode",
            "old mode", "new mode", "rename from", "rename to", "Binary files")
    for line in diff_text.splitlines():
        if line.startswith("@@"):
            # "@@ -10,6 +12,7 @@ def handler():" -> "@@ def handler():"
            parts = line.split("@@", 2)
            line = "@@" + (parts[2] if len(parts) > 2 else "")
        elif not line.startswith(kept):
            continue
        h.update(line.encode("utf-8", errors="replace"))
        h.update(b"\n")
    return h.hexdigest()


def gh_api(path: str, *, raw: bool = False):
    proc = subprocess.run(["gh", "api", path], capture_output=True, check=True)
    return proc.stdout if raw else json.loads(proc.stdout)


def set_output(**values: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    lines = "".join(f"{k}={v}\n" for k, v in values.items())
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(lines)
    sys.stdout.write(lines)


def previous_result(repo: str, branch: str, run_id: int, pr: int):
    """The result artifact of the newest earlier completed run of this workflow."""
    own = gh_api(f"repos/{repo}/actions/runs/{run_id}")
    workflow_id = own["workflow_id"]
    query = urllib.parse.urlencode({"branch": branch, "event": "pull_request", "per_page": 50})
    runs = gh_api(f"repos/{repo}/actions/runs?{query}")["workflow_runs"]
    earlier = sorted(
        (r for r in runs
         if r["workflow_id"] == workflow_id and r["id"] != run_id and r["status"] == "completed"),
        key=lambda r: r["created_at"],
        reverse=True,
    )
    for run in earlier:
        arts = gh_api(f"repos/{repo}/actions/runs/{run['id']}/artifacts")["artifacts"]
        art = next((a for a in arts if a["name"] == ARTIFACT and not a["expired"]), None)
        if art is None:
            continue  # cancelled or failed before recording: look further back
        blob = gh_api(f"repos/{repo}/actions/artifacts/{art['id']}/zip", raw=True)
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            result = json.loads(z.read("result.json"))
        if result.get("pr") != pr:
            return None
        result["run_url"] = run["html_url"]
        return result
    return None


def cmd_decide(args) -> int:
    with open(args.diff, encoding="utf-8", errors="replace") as f:
        fp = fingerprint(f.read(), args.model)
    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "result-seed.json"), "w", encoding="utf-8") as f:
        json.dump({"pr": args.pr, "fingerprint": fp, "model": args.model}, f)

    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        # Re-running the check is how a person asks Grok to look again (for example
        # after a false positive on code that has not changed).
        print("Fresh review: this is a re-run.")
        set_output(fingerprint=fp, reuse="false")
        return 0

    try:
        prior = previous_result(args.repo, args.branch, args.run_id, args.pr)
    except Exception as exc:  # any lookup failure: review afresh
        print(f"No reuse: lookup failed ({exc.__class__.__name__}).")
        set_output(fingerprint=fp, reuse="false")
        return 0

    if prior and prior.get("fingerprint") == fp and isinstance(prior.get("bugs"), int):
        print(f"Same changes as the review in {prior['run_url']}: reusing its result.")
        set_output(fingerprint=fp, reuse="true", prior_bugs=str(prior["bugs"]),
                   prior_run=prior["run_url"])
    else:
        reason = "no earlier review" if not prior else "the PR's own changes differ"
        print(f"Fresh review: {reason}.")
        set_output(fingerprint=fp, reuse="false")
    return 0


def cmd_record(args) -> int:
    with open(args.seed, encoding="utf-8") as f:
        seed = json.load(f)
    with open(args.review, encoding="utf-8") as f:
        review = json.load(f)
    seed["bugs"] = len(review.get("bugs") or [])
    seed["head_sha"] = review.get("head_sha")
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(seed, f)
    print(f"Recorded result: bugs={seed['bugs']} fingerprint={seed['fingerprint'][:12]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("fingerprint")
    p.add_argument("--diff", required=True)
    p.add_argument("--model", required=True)
    p = sub.add_parser("decide")
    for name in ("--diff", "--model", "--repo", "--branch", "--out-dir"):
        p.add_argument(name, required=True)
    p.add_argument("--pr", required=True, type=int)
    p.add_argument("--run-id", required=True, type=int)
    p = sub.add_parser("record")
    for name in ("--seed", "--review", "--out"):
        p.add_argument(name, required=True)
    args = parser.parse_args()
    if args.cmd == "fingerprint":
        with open(args.diff, encoding="utf-8", errors="replace") as f:
            print(fingerprint(f.read(), args.model))
        return 0
    return cmd_decide(args) if args.cmd == "decide" else cmd_record(args)


if __name__ == "__main__":
    sys.exit(main())
