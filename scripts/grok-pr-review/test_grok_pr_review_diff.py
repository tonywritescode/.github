"""Tests for grok_pr_review_diff: gh first, git when gh fails, and a clean failure.

A stub gh, first on PATH, plays GitHub and records its calls. git runs for real,
against a local repository that stands in for github.com. No network.
"""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parents[1] / ".github/workflows/reusable-grok-pr-review.yml"
sys.path.insert(0, str(HERE))
import grok_pr_review_diff as diff  # noqa: E402

TOKEN = "fake-gh-token-0123456789"
TOO_LARGE = ("could not find pull request diff: HTTP 406: Sorry, the diff exceeded the "
             "maximum number of lines (20000)\nPullRequest.diff too_large")

STUB_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_DIR/calls"
case "$1 $2" in
  "pr diff")
    if [ -n "${DIFF_ERROR:-}" ]; then
      echo "half a diff"
      echo "$DIFF_ERROR" >&2
      exit 1
    fi
    echo "diff from gh" ;;
  "api repos/o/r/compare/"*)
    if [ -n "${COMPARE_ERROR:-}" ]; then echo "$COMPARE_ERROR" >&2; exit 1; fi
    if [ -n "${COMPARE_REPLY:-}" ]; then echo "$COMPARE_REPLY"; exit 0; fi
    range="${2##*/}"
    git -C "$STUB_ORIGIN" merge-base "${range%...*}" "${range#*...}" ;;
  *) echo "stub gh: unexpected call" >&2; exit 99 ;;
esac
"""


class CollectTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "runner-temp"
        self.origin = self.root / "github" / "o" / "r.git"
        for d in (self.out, self.origin, self.root / "bin"):
            d.mkdir(parents=True)
        gh = self.root / "bin" / "gh"
        gh.write_text(STUB_GH)
        gh.chmod(0o755)

        self.git("init", "--quiet")
        self.commit("app.txt", "one\n")
        self.fork_point = self.git("rev-parse", "HEAD")
        self.commit("only-on-main.txt", "later\n")
        self.base = self.git("rev-parse", "HEAD")
        # The PR left main before main's last commit.
        self.git("checkout", "--quiet", "--detach", self.fork_point)
        self.head = self.commit("app.txt", "two\n")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgsign=false", *args],
            cwd=self.origin, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name, text):
        (self.origin / name).write_text(text)
        self.git("add", name)
        self.git("commit", "--quiet", "-m", name)
        return self.git("rev-parse", "HEAD")

    def collect(self, cwd=None, head=None, **env):
        """Run main() with the workflow's arguments and github.com replaced by self.origin."""
        argv = [diff.__file__, "--repo", "o/r", "--pr", "7", "--base-sha", self.base,
                "--head-sha", head or self.head, "--out-dir", str(self.out)]
        env = {"PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "STUB_DIR": str(self.root), "STUB_ORIGIN": str(self.origin),
               "GH_TOKEN": TOKEN, "GITHUB_SERVER_URL": "https://github.com",
               "GIT_CONFIG_COUNT": "1",
               "GIT_CONFIG_KEY_0": f"url.file://{self.root}/github/.insteadOf",
               "GIT_CONFIG_VALUE_0": "https://github.com/", **env}
        log = io.StringIO()
        before = os.getcwd()
        os.chdir(cwd or self.root)
        try:
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(log):
                code = diff.main()
        finally:
            os.chdir(before)
        self.log = log.getvalue()
        self.calls = (self.root / "calls").read_text()
        # These hold in every case.
        self.assertNotIn(TOKEN, self.log)
        self.assertLessEqual({p.name for p in self.out.iterdir()}, {"pr.diff", "pr-prompt.diff"},
                             "temporary files are removed")
        return code

    def read(self, name):
        return (self.out / name).read_text(encoding="utf-8")

    def assert_failed(self, message):
        self.assertEqual(list(self.out.iterdir()), [], "no diff is left to review")
        errors = [ln for ln in self.log.splitlines() if ln.startswith("::error::")]
        self.assertEqual(len(errors), 1)
        self.assertIn(message, errors[0])

    def test_gh_success_does_not_use_git(self):
        self.assertEqual(self.collect(), 0)
        self.assertEqual(self.read("pr.diff"), "diff from gh\n")
        self.assertEqual(self.read("pr-prompt.diff"), "diff from gh\n")
        self.assertEqual(self.calls, "pr diff 7 --repo o/r\n")

    def test_too_large_falls_back_to_the_merge_base_diff(self):
        self.assertEqual(self.collect(DIFF_ERROR=TOO_LARGE), 0)
        self.assertEqual(self.read("pr.diff").strip(),
                         self.git("diff", f"{self.base}...{self.head}"))
        self.assertIn("-one\n+two\n", self.read("pr.diff"))
        self.assertNotIn("only-on-main", self.read("pr.diff"))
        self.assertIn("too_large", self.log)

    def test_fallback_ignores_the_callers_repository_and_diff_config(self):
        # A shallow clone on a detached HEAD, without the PR's commits.
        clone = self.root / "clone"
        self.git("clone", "--quiet", "--depth=1", f"file://{self.origin}", str(clone))
        subprocess.run(["git", "checkout", "--quiet", "--detach"], cwd=clone, check=True)
        expected = self.git("diff", f"{self.base}...{self.head}")
        config = self.root / "gitconfig"
        config.write_text("[diff]\n\tnoprefix = true\n\tcontext = 0\n[color]\n\tui = always\n")
        self.assertEqual(self.collect(cwd=clone, DIFF_ERROR=TOO_LARGE, GIT_DIR=str(clone / ".git"),
                                      GIT_CONFIG_GLOBAL=str(config)), 0)
        self.assertEqual(self.read("pr.diff").strip(), expected)

    def test_more_than_20000_lines_are_truncated_for_the_prompt(self):
        self.git("checkout", "--quiet", "--detach", self.fork_point)
        head = self.commit("big.txt", "".join(f"line {i}\n" for i in range(25_000)))
        self.assertEqual(self.collect(head=head, DIFF_ERROR=TOO_LARGE), 0)
        full, prompt = self.read("pr.diff"), self.read("pr-prompt.diff")
        self.assertGreater(len(full.splitlines()), 20_000)
        self.assertIn("+line 24999\n", full)
        self.assertEqual(prompt, full[:180_000] + diff.TRUNCATED)

    def test_merge_base_lookup_failure_is_a_clear_error(self):
        self.assertEqual(self.collect(DIFF_ERROR=TOO_LARGE, COMPARE_ERROR="HTTP 404: Not Found"), 1)
        self.assert_failed("merge base lookup failed (exit 1): HTTP 404: Not Found")

    def test_merge_base_that_is_not_a_commit_is_refused(self):
        self.assertEqual(self.collect(DIFF_ERROR=TOO_LARGE, COMPARE_REPLY="--upload-pack=x"), 1)
        self.assert_failed("merge base lookup returned no commit")

    def test_fetch_failure_is_a_clear_error_and_leaves_no_old_diff(self):
        (self.out / "pr.diff").write_text("from an earlier job")
        self.assertEqual(self.collect(DIFF_ERROR=TOO_LARGE, COMPARE_REPLY="0" * 39 + "1"), 1)
        self.assert_failed("git fetch failed")


class RunTest(unittest.TestCase):
    def test_a_missing_command_is_a_diff_error(self):
        with self.assertRaisesRegex(diff.DiffError, "gh pr diff could not run: No such file"):
            diff.run("gh pr diff", "no-such-command-here", cwd=HERE)

    def test_a_stalled_command_is_a_diff_error(self):
        with mock.patch.object(diff, "TIMEOUT", 0.2), \
                self.assertRaisesRegex(diff.DiffError, "git fetch timed out"):
            diff.run("git fetch", "sleep", "5", cwd=HERE)


class WorkflowTest(unittest.TestCase):
    def test_the_workflow_collects_the_diff_with_this_script(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("grok-pr-review/grok_pr_review_diff.py", text)
        self.assertNotIn("gh pr diff \"", text)


if __name__ == "__main__":
    unittest.main()
