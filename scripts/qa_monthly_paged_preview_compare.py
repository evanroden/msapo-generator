"""Compare only matching paged browser receipts, never the historical route."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import qa_monthly_preview_a88_compare as historical

ROUTE = "paged-monthly-v1"


def compare(root):
    for capacity in ("uncapped", "capped", "larger"):
        receipt = json.loads((root / f"browser-{capacity}.json").read_text())
        if receipt.get("browser_route") != ROUTE:
            raise ValueError(f"Expected the paged browser route for {capacity}")
    return {**historical.browser(root), "browser_route": ROUTE}


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--root", type=Path, required=True)
    root = args.parse_args().root
    result = compare(root)
    output = root / "paged-browser-comparison.json"
    output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"receipt": str(output), "sha256": sha256(output.read_bytes()).hexdigest(), "result": result}, indent=2))


if __name__ == "__main__":
    main()
