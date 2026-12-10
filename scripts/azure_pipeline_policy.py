"""Secret-free exact-head selection and strict result gate for the Azure shadow CI."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

SHA = re.compile(r"[0-9a-f]{40}\Z")
JOBS = ("plan", "affected", "shard0", "shard1", "shard2", "shard3", "shard4", "container", "browser")


def require_sha(value: str) -> str:
    if not SHA.fullmatch(value):
        raise ValueError("Expected a full lowercase commit SHA")
    return value


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def identities(reason: str, checkout: str, source: str = "") -> tuple[str, str]:
    """Azure GitHub PR checkouts are two-parent merge refs; test the source head."""
    require_sha(checkout)
    if git("rev-parse", "HEAD") != checkout:
        raise ValueError("Checkout does not match the queued commit")
    if reason != "PullRequest":
        return checkout, checkout
    parents = git("rev-list", "--parents", "-n", "1", checkout).split()
    if len(parents) != 3 or parents[0] != checkout:
        raise ValueError("Expected the queued GitHub PR merge commit")
    base, head = map(require_sha, parents[1:])
    if source and require_sha(source) != head:
        raise ValueError("PR source commit does not match merge parent")
    return base, head


def checkout_exact(sha: str) -> None:
    require_sha(sha)
    git("checkout", "--detach", sha)
    if git("rev-parse", "HEAD") != sha:
        raise ValueError("Exact checkout failed")


def high_risk(path: str) -> bool:
    return (path.startswith(("runtime/", "pipelines/", "app/monthly_report_native", "app/office", "scripts/azure_pipeline", "scripts/ci_"))
            or path in {"app/document_generator.py", "app/monthly_report_checks.py", "app/monthly_report_pdf.py"}
            or "render" in Path(path).name.lower())


def select_tests(reason: str, base: str, sha: str, out: Path) -> str:
    require_sha(base)
    require_sha(sha)
    if git("rev-parse", "HEAD") != sha:
        raise ValueError("Selection must run on the exact tested checkout")
    out.write_text("", encoding="utf-8")
    if reason == "PullRequest":
        merge_base = git("merge-base", base, sha)
        paths = git("diff", "--no-renames", "--name-only", "-z", merge_base, sha).split("\0")
        if not any(high_risk(path) or "\n" in path for path in paths):
            subprocess.run([sys.executable, "scripts/ci_select_tests.py", "--event", "pull_request", "--base", base, "--head", sha, "--out", str(out)], check=True)
    return "affected" if out.stat().st_size else "full"


def require_gate(mode: str, results: dict[str, str]) -> None:
    if mode not in {"affected", "full"} or set(results) != set(JOBS):
        raise ValueError("Missing/invalid test plan or job results")
    expected = {job: "Succeeded" for job in JOBS}
    expected["affected"] = "Succeeded" if mode == "affected" else "Skipped"
    for index in range(5):
        expected[f"shard{index}"] = "Skipped" if mode == "affected" else "Succeeded"
    if results != expected:
        failed = [job for job in JOBS if results[job] != expected[job]]
        raise ValueError("Unexpected required job outcomes: " + ", ".join(failed))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "checkout", "affected", "gate"))
    args = parser.parse_args()
    if args.action == "plan":
        base, sha = identities(os.environ["BUILD_REASON"], os.environ["BUILD_SOURCEVERSION"], os.getenv("SYSTEM_PULLREQUEST_SOURCECOMMITID", ""))
        checkout_exact(sha)
        subprocess.run([sys.executable, "-m", "compileall", "-q", "app", "scripts", "tests", "pages", "run_web.py"], check=True)
        mode = select_tests(os.environ["BUILD_REASON"], base, sha, Path("selected-tests.txt"))
        print(f"Validated checkout plan: queued={os.environ['BUILD_SOURCEVERSION']} head={sha} base={base} mode={mode}")
        for name, value in {"sha": sha, "base": base, "mode": mode}.items():
            print(f"##vso[task.setvariable variable={name};isOutput=true;isReadOnly=true]{value}")
    elif args.action == "checkout":
        checkout_exact(os.environ["VALIDATED_SHA"])
    elif args.action == "affected":
        if select_tests("PullRequest", os.environ["VALIDATED_BASE"], os.environ["VALIDATED_SHA"], Path("selected-tests.txt")) != "affected":
            raise ValueError("Affected selection changed; do not pass a narrower gate")
    else:
        require_sha(os.environ["VALIDATED_SHA"])
        require_gate(os.environ["MODE"], {job: os.environ.get(job.upper(), "") for job in JOBS})
        print("Azure shadow gate passed for exact head " + os.environ["VALIDATED_SHA"])


if __name__ == "__main__":
    main()
