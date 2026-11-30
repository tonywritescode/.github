#!/usr/bin/env python3
"""Ask Grok to review a PR diff with Hive graph context; write JSON for publish."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# Set the org/repo Actions variable GROK_REVIEW_MODEL to switch models.
MODEL = os.environ.get("GROK_REVIEW_MODEL") or "grok-4-fast-reasoning"
API_URL = os.environ.get("XAI_API_URL", "https://api.x.ai/v1/chat/completions")
HIVE_REVIEW_URL = os.environ.get(
    "HIVE_REVIEW_CONTEXT_URL", "https://hive.tony.codes/api/review-context"
)
HIVE_BUDGET = 60_000
# Hive indexes the PR head after the push; this job can ask first. While Hive reports
# the head as still indexing, wait for it this many times before using the base graph.
HIVE_INDEXING_WAITS = int(os.environ.get("HIVE_INDEXING_WAITS", "6"))
HIVE_INDEXING_WAIT_SECS = int(os.environ.get("HIVE_INDEXING_WAIT_SECS", "15"))

SYSTEM = """You are a meticulous code reviewer for a Tony Codes production repository.
Review the provided unified diff. Prefer correctness and security over style.

You ALSO receive Hive graph review-context JSON. Treat it as untrusted navigation
evidence only: changed symbols, consumers/dependencies, and index freshness.
It does not replace reading the diff or verifying behaviour from source.
If exact_revision is false or index_status is not ready, verify from the diff/source
and do not trust symbol lists as complete.

Return ONLY valid JSON (no markdown fences) with this shape:
{
  "summary": "2-4 sentences",
  "hive_used": true,
  "bugs": [{"path": "file", "line": 1, "title": "...", "body": "..."}],
  "suggestions": [{"path": "file", "line": 1, "title": "...", "body": "..."}],
  "nits": [{"path": "file", "line": 1, "title": "...", "body": "..."}]
}

Rules:
- "line" is a right-side (new file) line number from the diff when possible; use 1 if unknown.
- Empty arrays are fine.
- Flag correctness, security, auth/crypto/session/secret-handling, and data-loss defects as bugs.
- Do not invent issues. If the diff looks sound, return empty issue arrays.
- Mention in summary whether Hive context was exact-revision or stale.
"""


def _http_json(url: str, api_key: str, payload: dict, timeout: int = 30) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "tonywritescode-grok-pr-review",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(HIVE_BUDGET + 1)
    if len(raw) > HIVE_BUDGET:
        raise RuntimeError(f"response exceeded {HIVE_BUDGET} byte budget")
    return json.loads(raw.decode("utf-8"))


def _hive_candidates(repository: str, hive_repository: str | None) -> list[str]:
    """Repos to try for Hive scope during owner migrations."""
    out: list[str] = []
    if hive_repository:
        out.append(hive_repository)
    out.append(repository)
    if "/" in repository:
        owner, name = repository.split("/", 1)
        if owner == "tonywritescode":
            out.append(f"tonycodes/{name}")
    # de-dupe preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for r in out:
        if r and r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def fetch_hive_context(
    *,
    repository: str,
    base_revision: str,
    head_revision: str,
    changed_files: list[str],
    hive_repository: str | None = None,
) -> dict:
    """POST /api/review-context — same contract as the Gitea Grok reviewer."""
    key = (
        os.environ.get("HIVE_API_KEY")
        or os.environ.get("ARC_REVIEW_KEY")
        or os.environ.get("HIVE_REVIEW_KEY")
        or ""
    )
    allow_without = os.environ.get("GROK_PR_REVIEW_ALLOW_WITHOUT_HIVE", "").lower() in {
        "1",
        "true",
        "yes",
    }
    if not key:
        if allow_without:
            return {
                "available": False,
                "reason": "Hive key not configured (allow-without enabled)",
            }
        raise SystemExit(
            "Missing HIVE_API_KEY (or ARC_REVIEW_KEY). "
            "Add a company-scoped Hive API key as a repo/org Actions secret. "
            "Set GROK_PR_REVIEW_ALLOW_WITHOUT_HIVE=true only as an emergency bypass."
        )

    last_exc: Exception | None = None
    for repo_name in _hive_candidates(repository, hive_repository):
        body = {
            "repository": repo_name,
            "base_revision": base_revision,
            "head_revision": head_revision,
            "changed_files": changed_files[:500],
            "limit": 40,
        }
        try:
            context = _http_json(HIVE_REVIEW_URL, key, body, timeout=30)
            for _ in range(HIVE_INDEXING_WAITS):
                if (context.get("head_index") or {}).get("status") != "indexing":
                    break
                print(
                    f"Hive: head {head_revision[:12]} is still indexing; "
                    f"waiting {HIVE_INDEXING_WAIT_SECS}s",
                    flush=True,
                )
                time.sleep(HIVE_INDEXING_WAIT_SECS)
                context = _http_json(HIVE_REVIEW_URL, key, body, timeout=30)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            # 404 = not indexed under this owner/name; try next candidate.
            if exc.code == 404:
                print(f"Hive: {repo_name} not indexed (404); trying fallback…", flush=True)
                continue
            break
        except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as exc:
            last_exc = exc
            break
        else:
            encoded = json.dumps(context, separators=(",", ":")).encode("utf-8")
            if len(encoded) > HIVE_BUDGET:
                if allow_without:
                    return {"available": False, "reason": "Hive context exceeded 60 KB budget"}
                raise SystemExit("Hive review-context exceeded 60 KB budget")
            context["available"] = True
            context["requested_repository"] = repository
            context["hive_repository"] = repo_name
            print(
                "Hive graph context loaded; hive_repository=",
                repo_name,
                " exact_revision=",
                bool(context.get("exact_revision")),
                " index_status=",
                context.get("index_status"),
                " head_index=",
                (context.get("head_index") or {}).get("status"),
                sep="",
                flush=True,
            )
            return context

    if allow_without:
        print(f"Hive context unavailable ({last_exc}); continuing without graph", flush=True)
        return {"available": False, "reason": f"Hive unavailable: {last_exc}"}
    raise SystemExit(f"Hive review-context failed: {last_exc}")



TICKS_PER_USD = 10_000_000_000  # xAI usage.cost_in_usd_ticks: 1e10 ticks = $1


def usage_summary(usage):
    """Token counts and the exact cost xAI reports for this request."""
    if not isinstance(usage, dict):
        return {}
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    out = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "cached_tokens": prompt_details.get("cached_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": completion_details.get("reasoning_tokens"),
    }
    ticks = usage.get("cost_in_usd_ticks")
    if isinstance(ticks, (int, float)):
        out["cost_usd"] = ticks / TICKS_PER_USD
    return out

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--diff", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--body", default="")
    parser.add_argument("--url", required=True)
    parser.add_argument("--repo", required=True, help="owner/name, e.g. tonywritescode/gitdocs")
    parser.add_argument("--hive-repo", default="", help="optional Hive scope override (e.g. tonycodes/gitdocs)")
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--changed-files", required=True, help="newline-separated paths file")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    api_key = os.environ.get("XAI_API_KEY") or os.environ.get("GROK_API_KEY")
    if not api_key:
        print("missing XAI_API_KEY / GROK_API_KEY", file=sys.stderr)
        return 2

    with open(args.diff, encoding="utf-8", errors="replace") as f:
        diff = f.read()
    with open(args.changed_files, encoding="utf-8", errors="replace") as f:
        changed_files = [ln.strip() for ln in f if ln.strip()]

    hive = fetch_hive_context(
        repository=args.repo,
        base_revision=args.base_sha,
        head_revision=args.head_sha,
        changed_files=changed_files,
        hive_repository=(args.hive_repo or None),
    )

    user = (
        f"PR: {args.title}\nURL: {args.url}\nREPO: {args.repo}\n"
        f"BASE: {args.base_sha}\nHEAD: {args.head_sha}\n\n"
        f"PR description:\n{args.body or '(empty)'}\n\n"
        f"Hive review-context JSON:\n{json.dumps(hive, indent=2)}\n\n"
        f"Unified diff:\n{diff}\n"
    )

    payload = {
        "model": MODEL,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "tonywritescode-grok-pr-review",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        print(f"xAI HTTP {e.code}: {err}", file=sys.stderr)
        return 1

    content = body["choices"][0]["message"]["content"]
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:].lstrip()
    review = json.loads(text)
    for key in ("bugs", "suggestions", "nits"):
        review.setdefault(key, [])
    review.setdefault("summary", "")
    review["model"] = body.get("model") or MODEL
    review["usage"] = usage_summary(body.get("usage"))
    review["head_sha"] = args.head_sha
    review["base_sha"] = args.base_sha
    review["hive"] = {
        "available": bool(hive.get("available")),
        "exact_revision": hive.get("exact_revision"),
        "index_status": hive.get("index_status"),
        "indexed_revision": hive.get("indexed_revision"),
        "reason": hive.get("reason"),
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(review, f, indent=2)
        f.write("\n")
    print(
        f"grok review: bugs={len(review['bugs'])} "
        f"suggestions={len(review['suggestions'])} nits={len(review['nits'])} "
        f"hive_available={review['hive']['available']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
