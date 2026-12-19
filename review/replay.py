"""Replay the read only reviews with independently provisioned framework checkouts."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(*argv):
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode not in (0, 1):
        raise RuntimeError(f"Review did not run: {result.stdout[:250]}")
    return json.loads(result.stdout)


def review(tools, work):
    for filename in ("framework.json", "product.json", "workflows.json"):
        shutil.copyfile(HERE / filename, work / filename)
    for package in ("src/marketer", "backend"):
        for source in (HERE.parent / package).rglob("*.py"):
            target = work / "source" / source.relative_to(HERE.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    for name in ("architecture-pro", "product-pro", "agent-core-pro"):
        executable = (
            tools / name / ".venv/bin/python" if name == "architecture-pro" else sys.executable
        )
        report = run(executable, "-IB", tools / name / "framework.py", work)
        if report["status"] not in ("review", "hold"):
            raise RuntimeError(report.get("hint", "Invalid review"))
        yield name, report
    engine = tools / "systems-pro" / "capacity.cjs"
    spec = json.loads((HERE / "capacity.json").read_text())
    for name in ("base", "reserve"):
        if name == "reserve":
            spec["model"]["name"] = "Campaign receipt reconciliation with a reserved closing worker"
            spec["grid"]["direct"] = [15, 16, 18]
            spec["options"]["minDirect"] = 15
        case = work / "scenario.json"
        case.write_text(json.dumps(spec))
        result = run("node", engine, case)
        output = work / "study.json"
        output.write_text(json.dumps(result))
        receipt = run("node", engine, "--verify", output)
        if not receipt["verified"]:
            raise RuntimeError("Capacity replay mismatch")
        yield (
            "systems-pro/" + name,
            dict(
                receipt=receipt,
                **{field: result[field] for field in ("work", "winner", "validation", "boundary")},
            ),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tools", type=Path, help="Parent of the four framework directories")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        reports = dict(review(args.tools.resolve(), Path(tmp)))
    print(json.dumps(reports, indent=2, sort_keys=True))
    # Holds are meaningful findings. Do not turn review evidence into release authority.
    if any(r.get("status", r.get("receipt", {}).get("status")) == "hold" for r in reports.values()):
        sys.exit(1)
