"""Run without the application's dependencies: python -m unittest discover -s tests -p test_azure_pipeline_policy.py."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import azure_pipeline_policy as policy
from scripts.azure_pipeline_release_contract import Image, Receipt, release

SHA = "a" * 40
OLD = "b" * 40
DIGEST = "registry.invalid/synthetic@sha256:" + "c" * 64
PREVIOUS = "registry.invalid/synthetic@sha256:" + "d" * 64


class GateTests(unittest.TestCase):
    def test_gate_matrix(self):
        for mode in ("affected", "full"):
            good = {job: "Succeeded" for job in policy.JOBS}
            good["affected"] = "Succeeded" if mode == "affected" else "Skipped"
            for n in range(5):
                good[f"shard{n}"] = "Skipped" if mode == "affected" else "Succeeded"
            policy.require_gate(mode, good)
            for job in policy.JOBS:
                for bad in ("Failed", "Canceled", "SucceededWithIssues", "Skipped", ""):
                    if bad != good[job]:
                        with self.subTest(mode=mode, job=job, bad=bad), self.assertRaises(ValueError):
                            policy.require_gate(mode, dict(good, **{job: bad}))
        with self.assertRaises(ValueError):
            policy.require_gate("unknown", {})

    def test_risk_matrix(self):
        self.assertFalse(policy.high_risk("tests/test_expense_coding.py"))
        for path in ("app/monthly_report_native_layout.py", "runtime/fonts.conf", "scripts/ci_select_tests.py", "pipelines/pytest.yml", "app/document_generator.py"):
            self.assertTrue(policy.high_risk(path), path)

    def test_exact_head(self):
        with patch.object(policy, "git", side_effect=[SHA, f"{SHA} {OLD} {'c'*40}"]):
            self.assertEqual(policy.identities("PullRequest", SHA, "c"*40), (OLD, "c"*40))
        with patch.object(policy, "git", side_effect=[SHA, f"{SHA} {OLD} {'c'*40}"]):
            with self.assertRaises(ValueError):
                policy.identities("PullRequest", SHA, OLD)
        with patch.object(policy, "git", return_value=OLD):
            with self.assertRaises(ValueError):
                policy.identities("Manual", SHA)

    def test_selector_synthetic_git(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
            git("init", "-q")
            git("config", "user.email", "synthetic@example.invalid")
            git("config", "user.name", "Synthetic")
            (repo / "scripts").mkdir()
            (repo / "scripts/ci_select_tests.py").write_bytes((root / "scripts/ci_select_tests.py").read_bytes())
            (repo / "tests").mkdir()
            (repo / "app").mkdir()
            (repo / "app/narrow.py").write_text("VALUE = 1\n")
            for n in range(12):
                content = "from app.narrow import VALUE\n" if n == 0 else ""
                (repo / f"tests/test_{n}.py").write_text(content + "def test_example(): pass\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            prior = Path.cwd()
            try:
                os.chdir(repo)
                for path, expected in (("app/narrow.py", "affected"), ("app/monthly_report_native_layout.py", "full"), ("requirements-dev.lock", "full"), (".github/workflows/tests.yml", "full"), ("unknown.blob", "full")):
                    git("checkout", "-q", "--detach", base)
                    item = repo / path
                    item.parent.mkdir(parents=True, exist_ok=True)
                    item.write_text("# synthetic change\n")
                    git("add", path)
                    git("commit", "-qm", "change")
                    head = git("rev-parse", "HEAD")
                    with self.subTest(path=path):
                        self.assertEqual(policy.select_tests("PullRequest", base, head, repo / "selected.txt"), expected)
                        if expected == "affected":
                            self.assertIn("tests/test_0.py", (repo / "selected.txt").read_text())
                        self.assertEqual(policy.select_tests("Schedule", base, head, repo / "selected.txt"), "full")
            finally:
                os.chdir(prior)


class FakeTarget:
    def __init__(self, failure=""):
        self.failure = failure
        self.app = self.backup = PREVIOUS
        self.events = []

    def tips(self):
        return (SHA, OLD) if self.failure == "diverge" or (self.failure == "stale" and "build" in self.events) else (SHA, SHA)

    def build(self, sha):
        self.events.append("build")
        return Image(DIGEST if self.failure != "tag" else "registry.invalid/synthetic:latest", sha)

    def images(self): return self.app, self.backup
    def protect_data(self):
        self.events.append("protect")
        if self.failure == "snapshot": raise RuntimeError("snapshot refused")
    def set_app(self, digest):
        self.events.append("app")
        self.app = digest
    def smoke(self, sha): return self.failure != "health"
    def set_backup(self, digest):
        if self.failure != "backup": self.backup = digest
    def restore(self, app, backup):
        self.events.append("rollback")
        self.app, self.backup = app, backup


class ReleaseTests(unittest.TestCase):
    def test_release_matrix(self):
        receipt = Receipt(SHA, "synthetic-run", "Succeeded", "full")
        good = FakeTarget()
        self.assertEqual(release(good, SHA, SHA, receipt).reference, DIGEST)
        self.assertEqual(good.images(), (DIGEST, DIGEST))
        self.assertEqual(good.events[:3], ["build", "protect", "app"])
        for failure in ("diverge", "stale", "tag", "snapshot", "health", "backup"):
            with self.subTest(failure=failure):
                target = FakeTarget(failure)
                with self.assertRaises((RuntimeError, ValueError)):
                    release(target, SHA, SHA, receipt)
                self.assertEqual(target.images(), (PREVIOUS, PREVIOUS))
                self.assertEqual("rollback" in target.events, failure in {"health", "backup"})
                self.assertEqual("app" in target.events, failure in {"health", "backup"})
        for checkout, bad in ((OLD, receipt), (SHA, Receipt(OLD, "run", "Succeeded", "full")), (SHA, Receipt(SHA, "run", "Failed", "full")), (SHA, Receipt(SHA, "run", "Succeeded", "affected"))):
            target = FakeTarget()
            with self.assertRaises(ValueError): release(target, SHA, checkout, bad)
            self.assertEqual(target.events, [])


if __name__ == "__main__":
    unittest.main()
