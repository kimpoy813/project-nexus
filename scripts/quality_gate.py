#!/usr/bin/env python3
"""Fail CI when the AI-SLOP score regresses past the recorded baseline.

``ai-slop-detector`` scores every file on how much of it is real implementation
(logic density, comment inflation, dependency usage) and reports structural
problems such as stubs, duplicated functions and swallowed exceptions. A single
absolute threshold only notices a catastrophe; a baseline notices slow decay, so
this wrapper compares the run against ``quality-baseline.json``.

Usage:
    python scripts/quality_gate.py            # gate (CI and local)
    python scripts/quality_gate.py --update   # record today's score as baseline
    python scripts/quality_gate.py --report   # print the detailed table
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "quality-baseline.json"

#: A run may drift this far above the baseline without failing: the analyzer's
#: churn/hotspot weighting moves a little with every commit.
ALLOWED_DRIFT = 1.5

#: Hard ceiling for the weighted deficit score (0 clean - 100 severe).
ABSOLUTE_CEILING = 30.0

#: Findings that must never be introduced at all.
FAILING_SEVERITIES = {"critical"}

#: Findings that mean the analyzer could not see the project's dependencies, so
#: its score is meaningless (and its baseline must not be recorded).
ENVIRONMENT_PATTERNS = {
    "runtime_unavailable_dependency": (
        "the analyzer could not import this project's dependencies, so every\n"
        "    framework import looks undeclared. Run the gate in an environment with\n"
        "    them installed:\n"
        "        pip install -r requirements.txt -r requirements-quality.txt"
    ),
}


def find_detector():
    """Return the detector executable, or exit with an install hint."""
    for name in ("ai-slop-detector", "slop-detector"):
        path = shutil.which(name)
        if path:
            return path
    sys.exit(
        "ai-slop-detector is not installed. Run:\n"
        "    pip install -r requirements-quality.txt\n"
        "then re-run this script."
    )


def run_detector(executable):
    """Run the analyzer and return its JSON result."""
    command = [
        executable,
        "--project",
        "--no-color",
        "--no-history",
        "--read-only",
        "--format",
        "json",
        ".",
    ]
    result = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        sys.exit(
            "The analyzer did not return JSON. Its output was:\n"
            f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
        )


def summarise(data):
    """Return (score, severity_counts, pattern_counts)."""
    severities = Counter()
    patterns = Counter()
    for file_result in data.get("file_results", []):
        for issue in file_result.get("pattern_issues", []):
            severities[issue.get("severity", "unknown")] += 1
            patterns[issue.get("pattern_id", "unknown")] += 1
    return round(float(data.get("weighted_deficit_score", 0.0)), 2), severities, patterns


def environment_problem(patterns):
    """Return why this run cannot be compared to a baseline, or ``None``."""
    for pattern_id, hint in ENVIRONMENT_PATTERNS.items():
        count = patterns.get(pattern_id)
        if count:
            return f"{count} x {pattern_id}: {hint}"
    return None


def load_baseline():
    if not BASELINE_PATH.is_file():
        return None
    try:
        return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_baseline(score, data):
    payload = {
        "score": score,
        "avg_deficit_score": round(float(data.get("avg_deficit_score", 0.0)), 2),
        "ldr": round(float(data.get("avg_ldr", 0.0)), 4),
        "files_analyzed": data.get("total_files", 0),
        "recorded": __import__("datetime").date.today().isoformat(),
        "tool": "ai-slop-detector",
        "note": (
            "Weighted deficit score of the project at the commit that recorded it. "
            "Lower is better; update with `python scripts/quality_gate.py --update` "
            "after an intentional improvement."
        ),
    }
    BASELINE_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def print_report(data, score, severities, patterns):
    print(f"Files analysed : {data.get('total_files', 0)}")
    print(f"Weighted score : {score} / 100 (lower is better)")
    print(f"Logic density  : {round(float(data.get('avg_ldr', 0.0)) * 100, 2)}%")
    print("Severities     : " + ", ".join(f"{name}={count}" for name, count in sorted(severities.items())))
    top = ", ".join(f"{name}={count}" for name, count in patterns.most_common(8))
    print(f"Top patterns   : {top or 'none'}")

    hotspots = data.get("priority_hotspots") or []
    if hotspots:
        print("Hotspots       :")
        for hotspot in hotspots[:5]:
            name = Path(str(hotspot.get("file_path") or hotspot.get("file"))).name
            print(
                f"  - {name}: priority {hotspot.get('priority_score', 0)}"
                f", deficit {hotspot.get('deficit_score', 0)}"
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="Record the current score as the baseline.")
    parser.add_argument("--report", action="store_true", help="Print the detailed measurement.")
    args = parser.parse_args()

    executable = find_detector()
    data = run_detector(executable)
    score, severities, patterns = summarise(data)

    if args.report:
        print_report(data, score, severities, patterns)

    # A missing dependency is not a regression, and recording it as a baseline
    # would let the next real regression pass. Stop before either.
    problem = environment_problem(patterns)
    if problem:
        print("slop gate: the analysis ran in an incomplete environment")
        print(f"  FAIL {problem}")
        return 1

    if args.update:
        payload = write_baseline(score, data)
        print(f"Baseline recorded: score {payload['score']} ({payload['files_analyzed']} files)")
        return 0

    baseline = load_baseline()
    limit = ABSOLUTE_CEILING
    if baseline:
        limit = min(limit, round(float(baseline["score"]) + ALLOWED_DRIFT, 2))

    failures = []
    if score > limit:
        failures.append(
            f"weighted deficit {score} exceeds the allowed {limit}"
            + (f" (baseline {baseline['score']})" if baseline else "")
        )
    for severity in FAILING_SEVERITIES:
        if severities.get(severity):
            failures.append(f"{severities[severity]} {severity} finding(s) must be fixed")

    print(
        f"slop gate: score {score} (limit {limit}, baseline "
        f"{baseline['score'] if baseline else 'none'}), "
        f"findings {sum(severities.values())}"
    )
    if failures:
        for failure in failures:
            print(f"  FAIL {failure}")
        print("Run `python scripts/quality_gate.py --report` for the hotspots.")
        return 1
    print("  PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
