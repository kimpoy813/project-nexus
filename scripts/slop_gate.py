#!/usr/bin/env python3
"""Fail CI when the design regresses past what Hallmark's checker accepts.

``scripts/vendor/sloplint.mjs`` reads rendered pages and stylesheets and reports
findings in three tiers. This wrapper decides which of them stop a merge:

    floor     a defect: a graphic with no name, a colour outside the palette, a
              transition on a property that re-lays-out the page. Always fails.
    reflex    a tell: the thing that makes a page look like it came out of a
              framework. Fails, unless the check is waived in the CSS stamp.
    finish    a craft point: tabular figures, balanced heads, one edge per box.
              Fails until it is either done or answered in the CSS stamp, so a
              new one forces a decision instead of quietly joining the pile.

What is left over — a WARN — is a check this codebase has looked at and kept:
the navbar's blur, a button's hover lift, a blockquote's stripe, and the stock
Tailwind palette classes that are still being migrated. Those are printed, not
policed, so the number is visible and can only go down.

Two contexts are linted, because the checker groups a document with the
stylesheets it can actually resolve:

    pages     ``.slop/``, the screens ``scripts/slop_render.py`` renders from a
              throwaway database. Linting templates instead would grade markup
              nobody ships; linting ``static/`` alongside the pages would grade
              vendored CSS this office never wrote.
    sheets    the twelve hand-written stylesheets in ``static/css/``. The
              generated ``nexus-utilities.css`` is excluded: it is Tailwind's
              output, and its preflight defaults are not our decisions.

Usage:
    python scripts/slop_gate.py               # render, lint, gate (CI and local)
    python scripts/slop_gate.py --no-render   # lint the snapshots already on disk
    python scripts/slop_gate.py --report      # also print every WARN
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

# A sibling script: `python scripts/slop_gate.py` puts this directory on
# sys.path, and slop_render imports nothing but the standard library at module
# level, so the render's carve-out list can be read straight off it.
import slop_render

REPO_ROOT = Path(__file__).resolve().parent.parent
SLOPLINT = REPO_ROOT / "scripts" / "vendor" / "sloplint.mjs"
RENDER = REPO_ROOT / "scripts" / "slop_render.py"
SNAPSHOTS = REPO_ROOT / ".slop"

#: The sheets this office wrote. `nexus-utilities.css` is Tailwind's build
#: output and is left out for the reason above.
SHEETS = tuple(
    sorted(
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / "static" / "css").glob("*.css")
        if p.name != "nexus-utilities.css"
    )
)

#: The screens whose markup belongs to a dependency rather than to this
#: codebase, repeated here on purpose. `scripts/slop_render.py` renders them and
#: writes them beside the linted set; this is the assertion that the carve-out
#: cannot grow without somebody editing a second file and reading this comment.
#: See VENDORED in that script for why Django's admin shell is not forked.
CARVE_OUT = frozenset({
    "django-admin-index",
    "django-admin-personnel-list",
    "django-admin-personnel-add",
    "django-admin-personnel-change",
    "django-admin-sitepage-list",
    "django-admin-pagesection-list",
    "django-admin-profile-list",
    "django-admin-user-list",
})

#: A grade that stops the merge.
BLOCKING_GRADES = frozenset({"FAIL", "REFLEX"})


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)


def lint(node: str, targets: list[str]) -> dict:
    """Run the checker over one context and return its JSON report."""
    proc = run([node, str(SLOPLINT), *targets, "--scope", "app", "--json"])
    if proc.returncode != 0 and not proc.stdout.strip():
        raise SystemExit(
            f"sloplint failed on {' '.join(targets[:2])}…\n{proc.stderr.strip()[:800]}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:  # a partial write is not a clean pass
        raise SystemExit(f"sloplint returned no JSON ({exc}):\n{proc.stdout[:400]}")


def blocks(finding: dict) -> bool:
    if finding["grade"] in BLOCKING_GRADES:
        return True
    # A craft point nobody has answered is an open question, not a WARN.
    return finding["tier"] == "finish" and finding["grade"] != "ANSWERED"


def summarise(label: str, report: dict, report_all: bool) -> tuple[int, list[dict]]:
    findings = report.get("findings", [])
    summary = report.get("summary", {})
    bad = [f for f in findings if blocks(f)]
    kept = Counter(f["gate"] for f in findings if not blocks(f))
    answered = sum(1 for f in findings if f["grade"] == "ANSWERED")

    # The checker's own tally is the cross-check on this wrapper's reading of
    # it: if it counted a failure or a reflex and nothing here is blocking, one
    # of the two is wrong, and the gate fails rather than passing on a bug in
    # its own classification.
    claimed = summary.get("fails", 0) + summary.get("reflex", 0)
    if claimed and not bad:
        print(f"\n{label}: FAIL the checker counted {claimed} finding(s) this gate did not classify as blocking")
        return 1, []

    print(f"\n{label}: {summary.get('files', 0)} documents")
    if bad:
        print(f"  FAIL {len(bad)} finding(s) to fix")
        for f in bad[:40]:
            where = Path(f["file"]).name
            print(f"    [{f['gate']}/{f['grade']}] {where}:{f['line']} {f['evidence']}")
            print(f"        fix: {f['fix']}")
        if len(bad) > 40:
            print(f"    … and {len(bad) - 40} more")
    else:
        print("  PASS nothing blocking")
    if answered:
        print(f"  {answered} answered in the CSS stamp")
    if kept:
        detail = ", ".join(f"{gate} ×{n}" for gate, n in kept.most_common())
        print(f"  {sum(kept.values())} kept as WARN: {detail}")
        if report_all:
            for f in findings:
                if not blocks(f) and f["grade"] != "ANSWERED":
                    print(f"    [{f['gate']}] {Path(f['file']).name}:{f['line']} {f['evidence']}")
    return len(bad), bad


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-render", action="store_true",
                        help="lint the snapshots already in .slop/ instead of re-rendering")
    parser.add_argument("--report", action="store_true",
                        help="print every WARN, not just the gate counts")
    args = parser.parse_args()

    node = shutil.which("node")
    if not node:
        print("  FAIL node is not on PATH; sloplint needs Node 18 or newer")
        return 1
    if not SLOPLINT.exists():
        print(f"  FAIL {SLOPLINT.relative_to(REPO_ROOT)} is missing; see scripts/vendor/LICENSES.txt")
        return 1

    # The carve-out is asserted before anything is rendered, so a screen moved
    # into it fails here rather than silently leaving the linted set.
    if slop_render.VENDORED != CARVE_OUT:
        extra = slop_render.VENDORED - CARVE_OUT
        gone = CARVE_OUT - slop_render.VENDORED
        print("  FAIL the screens rendered outside the lint do not match this gate")
        if extra:
            print(f"    added: {', '.join(sorted(extra))}")
        if gone:
            print(f"    removed: {', '.join(sorted(gone))}")
        print("    A dependency's markup is linted by its own authors. Moving a")
        print("    screen this codebase writes into that set is how a real")
        print("    finding disappears, so it takes an edit here too, with a")
        print("    reason in the comment above VENDORED in slop_render.py.")
        return 1

    if not args.no_render:
        print("rendering the screens…")
        proc = run([sys.executable, str(RENDER)])
        tail = [line for line in proc.stdout.splitlines() if line.strip()][-6:]
        for line in tail:
            print(f"  {line.strip()}")
        if proc.returncode != 0:
            print(f"  FAIL slop_render.py exited {proc.returncode}")
            print((proc.stderr or "").strip()[-1200:])
            return 1

    snapshots = sorted(SNAPSHOTS.glob("*.html"))
    if not snapshots:
        print(f"  FAIL no snapshots in {SNAPSHOTS.relative_to(REPO_ROOT)}/ — nothing was linted")
        return 1

    total = 0
    for label, targets in (
        ("pages", [str(SNAPSHOTS.relative_to(REPO_ROOT))]),
        ("sheets", list(SHEETS)),
    ):
        bad, _ = summarise(label, lint(node, targets), args.report)
        total += bad

    print()
    if total:
        print(f"FAIL {total} blocking finding(s)")
        return 1
    print(f"PASS {len(snapshots)} screens and {len(SHEETS)} stylesheets, nothing blocking")
    return 0


if __name__ == "__main__":
    sys.exit(main())
