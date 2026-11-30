"""Tests for grok_pr_review_reuse: when a review may be reused, and when it must not."""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import grok_pr_review_reuse as reuse  # noqa: E402

DIFF = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -10,6 +10,7 @@ def handler():
     a = 1
-    b = 2
+    b = 3
+    c = 4
     return a
"""


class FingerprintTest(unittest.TestCase):
    def test_base_merge_moves_lines_and_blobs_but_not_the_fingerprint(self):
        moved = DIFF.replace("index 1111111..2222222", "index 3333333..4444444").replace(
            "@@ -10,6 +10,7 @@", "@@ -42,6 +42,7 @@"
        )
        self.assertEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(moved, "m"))

    def test_moving_the_same_added_lines_elsewhere_is_a_new_fingerprint(self):
        # Same +/- lines, different surroundings: e.g. moved into an auth check.
        moved = DIFF.replace("def handler():", "def require_admin():").replace(
            "     a = 1", "     if not user.is_admin:")
        self.assertNotEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(moved, "m"))

    def test_a_base_change_next_to_the_pr_lines_gets_a_fresh_review(self):
        nearby = DIFF.replace("     return a", "     return a + 1")
        self.assertNotEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(nearby, "m"))

    def test_a_changed_line_of_the_pr_changes_the_fingerprint(self):
        self.assertNotEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(DIFF.replace("c = 4", "c = 5"), "m"))

    def test_another_file_or_model_changes_the_fingerprint(self):
        renamed = DIFF.replace("app.py", "api.py")
        self.assertNotEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(renamed, "m"))
        self.assertNotEqual(reuse.fingerprint(DIFF, "m"), reuse.fingerprint(DIFF, "other-model"))


def artifact_zip(result: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("result.json", json.dumps(result))
    return buf.getvalue()


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.diff = os.path.join(self.tmp, "pr.diff")
        with open(self.diff, "w") as f:
            f.write(DIFF)
        self.out = os.path.join(self.tmp, "github_output")
        open(self.out, "w").close()
        self.fp = reuse.fingerprint(DIFF, "m")

    def run_decide(self, api, attempt="1"):
        args = mock.Mock(diff=self.diff, model="m", repo="o/r", pr=7, branch="feat/x",
                         run_id=100, out_dir=os.path.join(self.tmp, "seed"))
        with mock.patch.object(reuse, "gh_api", side_effect=api), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": self.out, "GITHUB_RUN_ATTEMPT": attempt}), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(reuse.cmd_decide(args), 0)
        with open(self.out) as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def api(self, prior: dict | None, *, workflow_id=5, artifact=True):
        def fake(path, raw=False):
            if path == "repos/o/r/actions/runs/100":
                return {"workflow_id": 5}
            if path.startswith("repos/o/r/actions/runs?"):
                return {"workflow_runs": [
                    {"id": 90, "workflow_id": workflow_id, "status": "completed",
                     "created_at": "2026-01-01T00:00:00Z", "html_url": "https://run/90"},
                    {"id": 100, "workflow_id": 5, "status": "in_progress",
                     "created_at": "2026-01-02T00:00:00Z", "html_url": "https://run/100"},
                ]}
            if path == "repos/o/r/actions/runs/90/artifacts":
                return {"artifacts": [{"id": 1, "name": reuse.ARTIFACT, "expired": False}] if artifact else []}
            if path == "repos/o/r/actions/artifacts/1/zip":
                return artifact_zip(prior)
            raise AssertionError(f"unexpected {path}")
        return fake

    def test_same_changes_reuse_a_clean_result(self):
        out = self.run_decide(self.api({"pr": 7, "fingerprint": self.fp, "bugs": 0}))
        self.assertEqual((out["reuse"], out["prior_bugs"], out["prior_run"]), ("true", "0", "https://run/90"))

    def test_same_changes_reuse_a_failing_result(self):
        out = self.run_decide(self.api({"pr": 7, "fingerprint": self.fp, "bugs": 2}))
        self.assertEqual((out["reuse"], out["prior_bugs"]), ("true", "2"))

    def test_a_rerun_always_asks_grok_again(self):
        out = self.run_decide(self.api({"pr": 7, "fingerprint": self.fp, "bugs": 2}), attempt="2")
        self.assertEqual(out["reuse"], "false")

    def test_changed_code_is_reviewed_afresh(self):
        out = self.run_decide(self.api({"pr": 7, "fingerprint": "other", "bugs": 0}))
        self.assertEqual(out["reuse"], "false")

    def test_a_run_of_another_workflow_is_never_trusted(self):
        out = self.run_decide(self.api({"pr": 7, "fingerprint": self.fp, "bugs": 0}, workflow_id=6))
        self.assertEqual(out["reuse"], "false")

    def test_another_prs_result_is_never_reused(self):
        out = self.run_decide(self.api({"pr": 8, "fingerprint": self.fp, "bugs": 0}))
        self.assertEqual(out["reuse"], "false")

    def test_no_recorded_result_or_a_lookup_error_means_a_fresh_review(self):
        self.assertEqual(self.run_decide(self.api(None, artifact=False))["reuse"], "false")
        open(self.out, "w").close()

        def broken(path, raw=False):
            raise RuntimeError("HTTP 502")
        self.assertEqual(self.run_decide(broken)["reuse"], "false")


if __name__ == "__main__":
    unittest.main()
