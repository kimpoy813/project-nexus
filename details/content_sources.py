"""
The content-source registry: one catalogue of every no-code builder that a
public page can display.

Why this exists
---------------
A "content source" is a body of admin-managed data that already has its own
builder screen — Extension Thrust cards, Personnel, Activities, Processes,
Targets, the SDGs, and the Template Library. Before this module
each of those was described in four unrelated places:

  1. ``PageSection.Layout``            - the stored layout code
  2. ``resolve_section_data``          - an if/elif chain of querysets
  3. ``details/_page_section.html``    - an if/elif chain of markup
  4. ``accounts.views.cms``            - hardcoded per-page "linked data" dicts

Adding a builder meant editing all four, and forgetting one produced exactly
the failure this registry was written to end: a section that exists, holds
data, and renders nothing.

Now each source is declared once, here, and everything else reads from it:

  * the **block palette** in the page editor (drag a builder onto a page)
  * the **public renderer** (``block_template``)
  * the **nested editor** shown inside that section (``editor_template``)
  * the **query** that feeds the block (``resolve``)
  * the **"manage" link** to the standalone builder (``manager_url_name``)
  * the **drag-to-reorder** endpoint (``order_model``)

The registry keys are the ``PageSection.Layout`` values, so a section's layout
*is* the name of the source bound to it. Dropping a builder onto a page
creates a section with that layout; the data follows automatically, and lives
in exactly one place — the builder's own table.

Imports of ``details.models`` are deliberately deferred into the resolvers:
``models`` imports this module to derive its data layouts, so a module-level
import would be circular.
"""

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple


@dataclass(frozen=True)
class ContentSource:
    """One draggable no-code builder that a page section can display."""

    #: Matches the ``PageSection.Layout`` value that binds a section to it.
    key: str
    #: Name shown in the block palette and the section badge.
    label: str
    #: One line explaining what the block puts on the page.
    description: str
    #: Template rendering the block on a public page.
    block_template: str
    #: Callable ``(section) -> dict`` returning the block's context.
    resolve: Callable
    #: Standalone builder screen for this data, if it has one.
    manager_url_name: str = ""
    #: Nested CRUD partial shown inside the section in the page editor.
    editor_template: str = ""
    #: ``"app_label.ModelName"`` when the items carry an ``order`` column and
    #: can therefore be dragged into sequence inside their section.
    order_model: str = ""
    #: ``PageSection`` option fields that apply to this source, so the section
    #: form can show only the settings that mean something here.
    options: Tuple[str, ...] = field(default_factory=tuple)
    #: Heroicon-style path data for the palette tile.
    icon_path: str = ""

    @property
    def is_orderable(self):
        return bool(self.order_model)

    @property
    def has_editor(self):
        return bool(self.editor_template)


# ==============================================================
# RESOLVERS — the query behind each block
#
# Every resolver returns the context its block template renders. They are the
# single definition of "what this source shows", shared by the public pages,
# the admin preview, and the nested editors.
# ==============================================================


def _resolve_thrust(section):
    from .models import HomeThrust

    return {"thrusts": HomeThrust.objects.filter(is_visible=True)}


def _resolve_sdg(section):
    from .models import SustainableDevelopmentGoal

    return {"goals": SustainableDevelopmentGoal.objects.filter(is_visible=True)}


def _resolve_activities(section):
    from django.db.models import Max, Min

    from .models import Activity

    qs = (
        Activity.objects.prefetch_related("dates")
        .annotate(first_date=Min("dates__date"), last_date=Max("dates__date"))
        .order_by("-last_date", "-id")
    )
    if section.limit_count:
        qs = qs[: int(section.limit_count)]
    return {"activities": qs}


def _resolve_targets(section):
    from django.utils import timezone

    from .models import Target

    # Show each campus's metrics in the canonical METRIC_CHOICES order so the
    # per-campus cards and tables line up with the "all campuses" summary.
    metric_rank = {value: i for i, (value, _label) in enumerate(Target.METRIC_CHOICES)}

    def _progress(row):
        if not row.target:
            return None
        return round(100 * row.actual_total / row.target)

    def _pack(rows):
        """The ``by_campus`` / ``overall`` pair for one year's targets."""
        by_campus = OrderedDict()
        for row in rows:
            by_campus.setdefault(row.campus, []).append({
                "key": row.metric,
                "label": row.get_metric_display(),
                "target": row.target,
                "actual": row.actual_total,
                "progress": _progress(row),
            })
        for campus_targets in by_campus.values():
            campus_targets.sort(key=lambda t: metric_rank.get(t["key"], len(metric_rank)))

        overall = {}
        for key, label in Target.METRIC_CHOICES:
            target = sum(row.target for row in rows if row.metric == key)
            actual = sum(row.actual_total for row in rows if row.metric == key)
            overall[key] = {
                "label": label,
                "target": target,
                "actual": actual,
                "progress": round(100 * actual / target) if target else None,
            }
        return by_campus, overall

    # Load every year in one query: the block offers a year filter with every
    # year that has data, and switching years is Alpine-driven on the client.
    rows_by_year = OrderedDict()
    for row in Target.objects.all().order_by("-year", "campus", "metric"):
        rows_by_year.setdefault(row.year, []).append(row)

    available_years = sorted(rows_by_year, reverse=True)
    year = section.target_year or (
        available_years[0] if available_years else timezone.now().year
    )

    years = OrderedDict()
    for y in available_years:
        by_campus, overall = _pack(rows_by_year[y])
        years[y] = {"by_campus": by_campus, "overall": overall}

    # The year the page opens on: the configured one when it has data,
    # otherwise the newest year that does.
    if year in years:
        selected = years[year]
        year, by_campus, overall = year, selected["by_campus"], selected["overall"]
    else:
        year = available_years[0] if available_years else year
        by_campus, overall = (
            (years[year]["by_campus"], years[year]["overall"])
            if available_years
            else _pack([])
        )

    return {
        "year": year,
        "available_years": available_years,
        "years": years,
        "by_campus": by_campus,
        "overall": overall,
    }


def _resolve_workflow(section):
    """The three weighted phases and the ring labels the Services page draws.

    The weights live on ``WorkflowPhase`` because they also drive the progress
    maths elsewhere; only this presentation is admin-composed here.
    """
    from .models import WorkflowPhase

    phases = []
    weight_total = 0
    for phase in WorkflowPhase.ordered_visible():
        weight_total += phase.weight_percent
        phases.append(
            {
                "key": phase.key,
                "label": phase.label,
                "summary": phase.summary,
                "weight_label": phase.weight_label,
                "weight_percent": phase.weight_percent,
                # Drawn as an image, so the figure inside is decorative and the
                # number is never announced twice.
                "ring_label": f"{phase.label}: {phase.weight_percent}% of overall progress",
            }
        )
    return {"workflow_phases": phases, "workflow_weight_total": weight_total}


def _resolve_proposal_wizard(section):
    """The numbered steps of the proposal wizard, as published."""
    from proposals.views.constants import STEP_LABELS, TOTAL_STEPS

    return {
        "wizard_steps": STEP_LABELS,
        "total_wizard_steps": TOTAL_STEPS,
    }


def _resolve_processes(section):
    from .models import ExtensionProcess

    return {
        "processes": ExtensionProcess.objects.all()
        .prefetch_related("steps")
        .order_by("order", "id"),
    }


def _resolve_templates(section):
    from .models import DocumentTemplate

    return {
        "templates": DocumentTemplate.objects.filter(is_active=True).order_by(
            "category", "title"
        ),
    }


def _resolve_personnel(section):
    """The team, flat and in the tiers the section draws.

    ``personnel`` stays the ordered roster. ``personnel_groups`` is that roster
    split into its bands — Leadership, Chiefs, Coordinators, Staff — each with
    its own heading, its own reporting lines nested as a tree, and the name of
    the band above it hangs from (``details/hierarchy.py``).
    ``personnel_is_chart`` is the section's one switch: until somebody reports to
    somebody the bands hold the grid of faces this section has always shown, and
    from then on every band is a tier of one organizational chart.

    A limit cuts the roster, not the tiers or the people: someone cut away from
    their supervisor becomes a top-level box in their own band rather than
    disappearing, a band emptied by the limit is simply not drawn, and a tier
    whose supervisor was cut off hangs from nothing instead of from a band that
    no longer holds them.
    """
    from .hierarchy import bands, has_hierarchy
    from .models import Personnel

    people = list(
        Personnel.objects.select_related("supervisor").order_by("order", "pk")
    )
    if section.limit_count:
        people = people[: int(section.limit_count)]
    return {
        "personnel": people,
        "personnel_groups": bands(people),
        "personnel_is_chart": has_hierarchy(people),
    }


def _resolve_system_profile(section):
    """Facts about the system itself, for the About page.

    The copy lives in ``details.system_profile`` so the developer credit, the
    office, and the stack are defined once instead of drifting between the
    template, the README, and the deployment config.
    """
    from .system_profile import profile

    return {"profile": profile()}


def _campus_key(value):
    """Normalise a campus name so "Sta. Maria Campus" matches "Sta Maria"."""
    text = (value or "").lower().replace("campus", "")
    return "".join(character for character in text if character.isalnum())


def _resolve_campuses(section):
    """The campuses the office serves, with how many programs each has run.

    Campus rows are the institution's own (``accounts.Campus``); the programme
    counts come from the same directory the Programs page uses, so the two can
    never disagree. A campus named only on a proposal is still listed, because
    it is genuinely being served.
    """
    from accounts.models import Campus

    from .program_directory import build_program_entries

    entries = build_program_entries()
    counts = {}
    for entry in entries:
        key = _campus_key(entry.get("campus"))
        if key:
            counts[key] = counts.get(key, 0) + 1

    campuses = []
    seen = set()
    for campus in Campus.objects.all():
        key = _campus_key(campus.name)
        seen.add(key)
        campuses.append(
            {
                "name": campus.name,
                "label": f"{campus.name} Campus",
                "program_count": counts.get(key, 0),
            }
        )

    for entry in entries:
        key = _campus_key(entry.get("campus"))
        if not key or key in seen:
            continue
        seen.add(key)
        campuses.append(
            {
                "name": entry["campus"],
                "label": entry["campus"],
                "program_count": counts[key],
            }
        )

    campuses.sort(key=lambda campus: campus["label"].lower())
    return {
        "campuses": campuses,
        "campus_count": len(campuses),
        "program_count": len(entries),
    }


def _facet(entries, field, choices=None):
    """``[{value, label, count, percent}, ...]`` for a Programs-block filter.

    Counts are of the published entries only, so a filter never offers a value
    the visitor can select and then see nothing. ``percent`` is the share of
    the directory, which drives the overview bars. Choice fields keep the
    declared order (``choices``); free-text fields such as campus are sorted
    alphabetically.
    """
    counts = {}
    labels = {}
    for entry in entries:
        value = entry.get(field) or ""
        if not value:
            continue
        counts[value] = counts.get(value, 0) + 1
        if choices and value in dict(choices):
            labels[value] = str(dict(choices)[value])
        elif entry.get(f"{field}_label"):
            labels[value] = entry[f"{field}_label"]

    if choices:
        ordered = [value for value, _label in choices if value in counts]
    else:
        ordered = sorted(counts, key=str.lower)

    total = len(entries)
    return [
        {
            "value": value,
            "label": labels.get(value, value),
            "count": counts[value],
            "percent": round(100 * counts[value] / total) if total else 0,
        }
        for value in ordered
    ]


# The fourth field is the swatch a legend or a bar draws for that series. These
# are token references rather than hex values: the series is the office's own
# palette (green, maroon, amber, a second green, and the neutral for "others"),
# so a brand change in Site Configuration reaches the charts too, and no colour
# here is a literal a linter has to guess at. Each resolves dark enough to hold
# 3:1 against the paper, which is what a graphic object needs.
_EXTENSION_TYPE_SERIES = (
    ("COMMUNITY_BASED", "Community-based", "Community-based", "var(--nx-warn)"),
    ("REQUEST_BASED", "Request-based", "Request-based", "var(--nx-maroon)"),
    ("RESEARCH_BASED", "Research-based", "Research-based", "var(--nx-brand)"),
)

_RESEARCH_BASIS_SERIES = (
    ("FACULTY", "Based on Faculty Research", "Faculty Research", "var(--nx-brand)"),
    ("STUDENT", "Based on Student Research", "Student Research", "var(--nx-ok)"),
    ("OTHERS", "Others", "Others", "var(--nx-subtle)"),
)

_PROPONENT_SERIES = (
    ("FACULTY", "Faculty", "Faculty", "var(--nx-brand)"),
    ("JOINT", "Joint", "Joint", "var(--nx-maroon)"),
    ("STUDENT", "Student", "Student", "var(--nx-warn)"),
)

_DIRECTORY_COLUMNS = (
    ("year", "Year", True, True),
    ("campus", "Campus", True, True),
    ("title", "Program title", True, True),
    ("extension_type_label", "Extension type", True, True),
    ("research_basis_label", "Research basis", True, False),
    ("led_by_label", "Led by", True, False),
    ("target_community", "Target community / beneficiaries", True, True),
    ("duration", "Duration & frequency", True, False),
    ("objectives", "Objectives", False, False),
    ("research_output", "Research output applied", False, False),
    ("expected_deliverables", "Expected deliverables", False, False),
    ("student_participants", "Students", True, False),
    ("faculty_participants", "Faculty", True, False),
    ("research_staff_participants", "Research staff", False, False),
    ("beneficiaries", "Beneficiaries", True, True),
    ("document_url", "Document link", False, False),
)


def _format_campus_label(raw_name):
    name = (raw_name or "").strip()
    if not name:
        return ""
    if name.lower() == "sta maria":
        return "Sta. Maria Campus"
    if name.lower().endswith("campus"):
        return name
    return f"{name} Campus"


def _build_donut_series(entries, field, definitions):
    counts = {}
    for entry in entries:
        val = entry.get(field) or ""
        if val:
            counts[val] = counts.get(val, 0) + 1

    total = len(entries)
    cumulative = 0.0
    series = []
    for value, label, short_label, color in definitions:
        count = counts.get(value, 0)
        percent = round(100 * count / total) if total else 0
        dash = round(100.0 * count / total, 3) if total and count else 0.0
        gap = round(100.0 - dash, 3)
        dashoffset = round(25.0 - cumulative, 3)
        cumulative += dash
        series.append(
            {
                "value": value,
                "label": label,
                "short_label": short_label,
                "color": color,
                "count": count,
                "percent": percent,
                "dash": dash,
                "gap": gap,
                "dashoffset": dashoffset,
            }
        )
    return series


def _build_campus_overview(entries):
    from accounts.models import Campus

    counts = {}
    entry_labels = {}
    for entry in entries:
        raw = (entry.get("campus") or "").strip()
        key = _campus_key(raw)
        if not key:
            continue
        counts[key] = counts.get(key, 0) + 1
        entry_labels.setdefault(key, raw)

    campus_rows = {}
    for campus in Campus.objects.all():
        key = _campus_key(campus.name)
        if not key:
            continue
        label = entry_labels.get(key) or _format_campus_label(campus.name)
        campus_rows[key] = {
            "key": key,
            "value": entry_labels.get(key, label),
            "label": label,
            "count": counts.get(key, 0),
        }

    for key, count in counts.items():
        if key not in campus_rows:
            label = entry_labels.get(key) or key.title()
            campus_rows[key] = {
                "key": key,
                "value": label,
                "label": label,
                "count": count,
            }

    total = len(entries)
    ordered = sorted(
        campus_rows.values(),
        key=lambda row: (-row["count"], row["label"].lower()),
    )
    for row in ordered:
        row["percent"] = round(100 * row["count"] / total) if total else 0
    return ordered


def _build_year_overview(year_counts, total):
    from django.utils import timezone

    current_year = timezone.localdate().year
    start_year = min([2014, *year_counts.keys()])
    end_year = max([current_year, *year_counts.keys()])
    max_count = max(year_counts.values(), default=0)

    years = []
    for year in range(start_year, end_year + 1):
        count = year_counts.get(year, 0)
        years.append(
            {
                "value": str(year),
                "label": str(year),
                "short_label": str(year)[-2:],
                "count": count,
                "percent": round(100 * count / total) if total else 0,
                "bar_percent": round(100 * count / max_count) if max_count else 0,
            }
        )
    return years, f"{start_year} to {end_year}"


def _rank_leaderboard(rows, metric="programs"):
    """Sort and assign competition ranks (1, 1, 3...) for positive activity."""
    if metric == "completed":
        sort_key = lambda r: (
            -r["completed"],
            -r["programs"],
            -r["beneficiaries"],
            r["label"].lower(),
            r["subtitle"].lower(),
        )
    elif metric == "beneficiaries":
        sort_key = lambda r: (
            -r["beneficiaries"],
            -r["programs"],
            -r["completed"],
            r["label"].lower(),
            r["subtitle"].lower(),
        )
    else:
        metric = "programs"
        sort_key = lambda r: (
            -r["programs"],
            -r["completed"],
            -r["beneficiaries"],
            r["label"].lower(),
            r["subtitle"].lower(),
        )

    ordered = sorted(rows, key=sort_key)
    max_val = max((r[metric] for r in ordered), default=0)

    prev_score = None
    current_rank = 0
    for idx, row in enumerate(ordered, start=1):
        val = row[metric]
        if val > 0:
            score_tuple = (row["programs"], row["completed"], row["beneficiaries"])
            if score_tuple != prev_score:
                current_rank = idx
                prev_score = score_tuple
            row["rank"] = current_rank
        else:
            row["rank"] = None
        row["bar_percent"] = round(100 * val / max_val) if max_val > 0 else 0
    return ordered


def _build_rankings(entries, campus_overview):
    from accounts.models import College, Department
    from .program_directory import scoped_org_key

    campus_map = {
        row["key"]: {
            "key": row["key"],
            "label": row["label"],
            "subtitle": "ISPSC Campus",
            "programs": 0,
            "completed": 0,
            "beneficiaries": 0,
        }
        for row in campus_overview
    }

    college_map = {}
    for col in College.objects.select_related("campus").all():
        ck = _campus_key(col.campus.name) if col.campus_id else ""
        key = scoped_org_key(ck, col.name)
        if not key:
            continue
        college_map[key] = {
            "key": key,
            "label": col.name,
            "subtitle": _format_campus_label(col.campus.name) if col.campus_id else "",
            "programs": 0,
            "completed": 0,
            "beneficiaries": 0,
        }

    program_map = {}
    for dept in Department.objects.select_related("campus", "college").all():
        ck = _campus_key(dept.campus.name) if dept.campus_id else ""
        key = scoped_org_key(ck, dept.name)
        if not key:
            continue
        campus_lbl = _format_campus_label(dept.campus.name) if dept.campus_id else ""
        college_lbl = dept.college.name if dept.college_id else ""
        subtitle = " · ".join(part for part in (campus_lbl, college_lbl) if part)
        program_map[key] = {
            "key": key,
            "label": dept.name,
            "subtitle": subtitle,
            "programs": 0,
            "completed": 0,
            "beneficiaries": 0,
        }

    faculty_map = {}

    for entry in entries:
        is_comp = 1 if entry.get("is_completed") else 0
        ben = entry.get("beneficiaries") or 0

        ck = entry.get("campus_key") or _campus_key(entry.get("campus"))
        if ck:
            if ck not in campus_map:
                campus_map[ck] = {
                    "key": ck,
                    "label": entry.get("campus") or ck.title(),
                    "subtitle": "ISPSC Campus",
                    "programs": 0,
                    "completed": 0,
                    "beneficiaries": 0,
                }
            campus_map[ck]["programs"] += 1
            campus_map[ck]["completed"] += is_comp
            campus_map[ck]["beneficiaries"] += ben

        col_key = entry.get("college_key") or ""
        if col_key:
            if col_key not in college_map:
                college_map[col_key] = {
                    "key": col_key,
                    "label": entry.get("college") or col_key,
                    "subtitle": _format_campus_label(entry.get("campus")),
                    "programs": 0,
                    "completed": 0,
                    "beneficiaries": 0,
                }
            college_map[col_key]["programs"] += 1
            college_map[col_key]["completed"] += is_comp
            college_map[col_key]["beneficiaries"] += ben

        prog_key = entry.get("program_key") or ""
        if prog_key:
            if prog_key not in program_map:
                campus_lbl = _format_campus_label(entry.get("campus"))
                college_lbl = entry.get("college") or ""
                program_map[prog_key] = {
                    "key": prog_key,
                    "label": entry.get("department") or prog_key,
                    "subtitle": " · ".join(p for p in (campus_lbl, college_lbl) if p),
                    "programs": 0,
                    "completed": 0,
                    "beneficiaries": 0,
                }
            program_map[prog_key]["programs"] += 1
            program_map[prog_key]["completed"] += is_comp
            program_map[prog_key]["beneficiaries"] += ben

        for credit in entry.get("faculty_credits") or ():
            fk = credit.get("key") or ""
            if not fk:
                continue
            if fk not in faculty_map:
                faculty_map[fk] = {
                    "key": fk,
                    "label": credit.get("label") or fk,
                    "subtitle": credit.get("subtitle") or "",
                    "programs": 0,
                    "completed": 0,
                    "beneficiaries": 0,
                }
            faculty_map[fk]["programs"] += 1
            faculty_map[fk]["completed"] += is_comp
            faculty_map[fk]["beneficiaries"] += ben

    return {
        "campuses": _rank_leaderboard(list(campus_map.values()), "programs"),
        "colleges": _rank_leaderboard(list(college_map.values()), "programs"),
        "programs": _rank_leaderboard(list(program_map.values()), "programs"),
        "faculty": _rank_leaderboard(list(faculty_map.values()), "programs"),
    }


def _resolve_programs(section):
    """The Programs directory: merged entries, their facets, overview charts, and totals.

    Entries come from ``details.program_directory``, which reads approved and
    legacy proposals — the only place a program is recorded — so the page shows
    the office's real inventory with each program's own document, instead of a
    second copy of it. The summary cards and five overview charts always render
    with baseline zero slots even before the first program is published.
    """
    from .program_directory import (
        EXTENSION_TYPE_LABELS,
        LED_BY_LABELS,
        RESEARCH_BASIS_LABELS,
        build_program_entries,
        program_entry_stats,
    )

    entries = build_program_entries()

    year_counts = {}
    for entry in entries:
        if entry["year"]:
            year_counts[entry["year"]] = year_counts.get(entry["year"], 0) + 1

    campus_overview = _build_campus_overview(entries)
    year_overview, year_range_label = _build_year_overview(year_counts, len(entries))
    extension_types_overview = _build_donut_series(
        entries, "extension_type", _EXTENSION_TYPE_SERIES
    )
    research_bases_overview = _build_donut_series(
        entries, "research_basis", _RESEARCH_BASIS_SERIES
    )
    proponents_overview = _build_donut_series(
        entries, "led_by", _PROPONENT_SERIES
    )

    stats = program_entry_stats(entries, total_campuses=len(campus_overview))
    columns = [
        {
            "key": key,
            "label": label,
            "default": is_default,
            "minimal": is_minimal,
        }
        for key, label, is_default, is_minimal in _DIRECTORY_COLUMNS
    ]
    filter_options = {
        "campuses": sorted(campus_overview, key=lambda row: row["label"].lower()),
        "years": list(reversed(year_overview)),
        "extension_types": extension_types_overview,
        "research_bases": research_bases_overview,
        "proponents": proponents_overview,
    }
    overview = {
        "year_range_label": year_range_label,
        "years": year_overview,
        "campuses": campus_overview,
        "extension_types": extension_types_overview,
        "research_bases": research_bases_overview,
        "proponents": proponents_overview,
    }
    rankings = _build_rankings(entries, campus_overview)

    return {
        "programs": entries,
        "stats": stats,
        "overview": overview,
        "rankings": rankings,
        "filter_options": filter_options,
        "columns": columns,
        "overview_seed": {
            "stats": stats,
            "overview": overview,
            "rankings": rankings,
            "columns": columns,
            "programs": entries,
        },
        "facets": {
            "campuses": _facet(entries, "campus"),
            "years": [
                {
                    "value": year,
                    "label": str(year),
                    "count": year_counts[year],
                    "percent": (
                        round(100 * year_counts[year] / len(entries))
                        if entries
                        else 0
                    ),
                }
                for year in sorted(year_counts, reverse=True)
            ],
            "extension_types": _facet(
                entries, "extension_type", tuple(EXTENSION_TYPE_LABELS.items())
            ),
            "research_bases": _facet(
                entries, "research_basis", tuple(RESEARCH_BASIS_LABELS.items())
            ),
            "proponents": _facet(
                entries, "led_by", tuple(LED_BY_LABELS.items())
            ),
        },
    }


# Same rule as the series tables above: token references, not hex.
_GALLERY_SOURCE_SERIES = (
    ("TERMINAL_REPORT", "Terminal report", "Terminal report", "var(--nx-brand)"),
    ("LEGACY", "Legacy upload", "Legacy upload", "var(--nx-maroon)"),
)


def _resolve_gallery(section):
    """Photos for the Gallery block: the documentation filed with a proposal.

    The terminal report requires *photo documentation in action with caption*
    (appendix E.13), so the proponent uploads those photos with the report and
    the Gallery shows them. Legacy activities have no terminal report in the
    system, so the office attaches the same kind of photos while importing the
    legacy proposal.

    One structure, one place: a photo belongs to the activity it documents, so
    it can never appear in the gallery without the program behind it. Each
    entry is a plain dict, so the block template does not care where an image
    came from. Summary KPIs, visual overview charts, and filter controls always
    render with baseline zero slots even before the first photo is uploaded.
    """
    from proposals.models import DocumentationPhoto, Proposal

    photos = (
        DocumentationPhoto.objects.filter(
            is_visible=True,
            proposal__proposal_status__in=["APPROVED", "COMPLETED"],
        )
        .exclude(proposal__status=Proposal.OverallStatus.REJECTED)
        .select_related("proposal")
        .order_by("-proposal__estimated_year", "-proposal__last_saved_at", "order", "id")
    )

    entries = []
    seed_photos = []
    year_counts = {}
    activity_ids = set()
    campus_keys = set()
    terminal_report_count = 0
    legacy_count = 0

    for idx, photo in enumerate(photos):
        if not photo.image:
            continue
        proposal = photo.proposal
        taken_on = photo.uploaded_at.date() if photo.uploaded_at else None
        year_int = proposal.estimated_year or (taken_on.year if taken_on else None)
        if year_int:
            year_counts[year_int] = year_counts.get(year_int, 0) + 1
        year_str = str(year_int) if year_int else ""
        campus_raw = (proposal.campus or "").strip()
        campus_key = _campus_key(campus_raw)
        if campus_key:
            campus_keys.add(campus_key)
        activity_ids.add(proposal.id)
        source = "LEGACY" if proposal.is_legacy else "TERMINAL_REPORT"
        if source == "LEGACY":
            legacy_count += 1
        else:
            terminal_report_count += 1
        source_label = "Legacy upload" if proposal.is_legacy else "Terminal report"
        title = photo.caption or proposal.display_title
        caption = photo.caption if photo.caption != proposal.display_title else ""
        subtitle = proposal.display_title
        key = f"photo-{photo.id}"

        entries.append(
            {
                "key": key,
                "order_index": idx,
                "proposal_id": proposal.id,
                "image_url": photo.image.url,
                "title": title,
                "caption": caption,
                "subtitle": subtitle,
                "campus": campus_raw,
                "campus_key": campus_key,
                "year": year_str,
                "taken_on": taken_on,
                "source": source,
                "source_label": source_label,
            }
        )
        seed_photos.append(
            {
                "key": key,
                "order_index": idx,
                "proposal_id": proposal.id,
                "title": title,
                "caption": caption,
                "subtitle": subtitle,
                "campus": campus_raw,
                "campus_key": campus_key,
                "year": year_str,
                "taken_on": taken_on.isoformat() if taken_on else "",
                "source": source,
                "source_label": source_label,
            }
        )

    campus_overview = _build_campus_overview(entries)
    year_overview, year_range_label = _build_year_overview(year_counts, len(entries))
    sources_overview = _build_donut_series(
        entries, "source", _GALLERY_SOURCE_SERIES
    )

    stats = {
        "photo_count": len(entries),
        "activity_count": len(activity_ids),
        "campus_count": len(campus_keys),
        "total_campuses": len(campus_overview),
        "terminal_report_count": terminal_report_count,
        "legacy_count": legacy_count,
    }
    overview = {
        "year_range_label": year_range_label,
        "years": year_overview,
        "campuses": campus_overview,
        "sources": sources_overview,
    }
    filter_options = {
        "campuses": sorted(campus_overview, key=lambda row: row["label"].lower()),
        "years": list(reversed(year_overview)),
        "sources": sources_overview,
    }

    return {
        "photos": entries,
        "photo_count": len(entries),
        "stats": stats,
        "overview": overview,
        "filter_options": filter_options,
        "gallery_seed": {
            "stats": stats,
            "overview": overview,
            "photos": seed_photos,
        },
    }


# ==============================================================
# THE REGISTRY
# ==============================================================

_SOURCES = (
    ContentSource(
        key="THRUST",
        label="Extension Thrust cards",
        description="The thrust cards maintained in the Extension Thrust builder.",
        block_template="details/blocks/thrust.html",
        resolve=_resolve_thrust,
        manager_url_name="home_sections_manager",
        editor_template="dashboard/admin/_home_inline_thrusts.html",
        order_model="details.HomeThrust",
        icon_path="M5 3v4M3 5h4M6 17v4m-2-2h4m5-16l2.286 6.857L21 12l-5.714 2.143L13 21l-2.286-6.857L5 12l5.714-2.143L13 3z",
    ),
    ContentSource(
        key="PROCESSES",
        label="Extension Processes",
        description="Every process and its steps, which can be nested to any depth, from the Process Builder.",
        block_template="details/blocks/processes.html",
        resolve=_resolve_processes,
        manager_url_name="processes_list",
        editor_template="dashboard/admin/_home_inline_processes.html",
        order_model="details.ExtensionProcess",
        icon_path="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-3 7h3m-3 4h3m-6-4h.01M9 16h.01",
    ),
    ContentSource(
        key="TARGETS",
        label="Extension Targets",
        description="Target vs. actual figures for a year, by campus.",
        block_template="details/blocks/targets.html",
        resolve=_resolve_targets,
        manager_url_name="targets_list",
        editor_template="dashboard/admin/_home_inline_targets.html",
        options=("target_year",),
        icon_path="M9 17v-2m3 2v-4m3 4v-6m2 10H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z",
    ),
    ContentSource(
        key="PERSONNEL",
        label="Extension Personnel",
        description="Photos, names, and positions of the extension team.",
        block_template="details/blocks/personnel.html",
        resolve=_resolve_personnel,
        manager_url_name="personnel_list",
        editor_template="dashboard/admin/_home_inline_personnel.html",
        options=("limit_count",),
        icon_path="M12 4.354a4 4 0 110 5.292M15 21H3v-1a6 6 0 0112 0v1zm0 0h6v-1a6 6 0 00-9-5.197M13 7a4 4 0 11-8 0 4 4 0 018 0z",
    ),
    ContentSource(
        key="SDG",
        label="Sustainable Development Goals",
        description="The SDG cards, each with its own artwork and label.",
        block_template="details/blocks/sdg.html",
        resolve=_resolve_sdg,
        manager_url_name="sdg_goals_manager",
        editor_template="dashboard/admin/_inline_sdgs.html",
        order_model="details.SustainableDevelopmentGoal",
        icon_path="M3.055 11H5a2 2 0 012 2v1a2 2 0 002 2 2 2 0 012 2v2.945M8 3.935V5.5A2.5 2.5 0 0010.5 8h.5a2 2 0 012 2 2 2 0 104 0 2 2 0 012-2h1.064M15 20.488V18a2 2 0 012-2h3.064M21 12a9 9 0 11-18 0 9 9 0 0118 0z",
    ),
    ContentSource(
        key="ACTIVITIES",
        label="Extension Activities",
        description="Activity cards with their dates and cover images.",
        block_template="details/blocks/activities.html",
        resolve=_resolve_activities,
        manager_url_name="activities_list",
        editor_template="dashboard/admin/_home_inline_activities.html",
        options=("limit_count",),
        icon_path="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z",
    ),
    ContentSource(
        key="TEMPLATES",
        label="Template Library",
        description="Downloadable office templates published in the Template Library.",
        block_template="details/blocks/templates.html",
        resolve=_resolve_templates,
        manager_url_name="document_templates_list",
        editor_template="dashboard/admin/_inline_document_templates.html",
        icon_path="M8 7v8a2 2 0 002 2h6M8 7V5a2 2 0 012-2h4.586a1 1 0 01.707.293l4.414 4.414a1 1 0 01.293.707V15a2 2 0 01-2 2h-2M8 7H6a2 2 0 00-2 2v10a2 2 0 002 2h8a2 2 0 002-2v-2",
    ),
    ContentSource(
        key="PROGRAMS",
        label="Extension Programs",
        description="The searchable directory of extension programs, with live filters and totals.",
        block_template="details/blocks/programs.html",
        resolve=_resolve_programs,
        manager_url_name="programs_list",
        icon_path="M4 6h16M4 10h16M4 14h10M4 18h10M18 14l2 2 3-3",
    ),
    ContentSource(
        key="SYSTEM_PROFILE",
        label="System profile",
        description="Who developed NExUS, who it was built for, and what it runs on.",
        block_template="details/blocks/system_profile.html",
        resolve=_resolve_system_profile,
        icon_path="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z",
    ),
    ContentSource(
        key="WORKFLOW",
        label="Workflow phases",
        description="The weighted proposal phases drawn as progress rings.",
        block_template="details/blocks/workflow.html",
        resolve=_resolve_workflow,
        manager_url_name="workflow_phases_manager",
        icon_path="M11 3.055A9.001 9.001 0 1020.945 13H11V3.055z M20.488 9H15V3.512A9.025 9.025 0 0120.488 9z",
    ),
    ContentSource(
        key="PROPOSAL_WIZARD",
        label="Proposal wizard checklist",
        description="Every section a proponent fills in before submitting.",
        block_template="details/blocks/proposal_wizard.html",
        resolve=_resolve_proposal_wizard,
        icon_path="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z",
    ),
    ContentSource(
        key="CAMPUSES",
        label="Campuses",
        description="The institution's campuses, each with the number of programs it has run.",
        block_template="details/blocks/campuses.html",
        resolve=_resolve_campuses,
        icon_path="M3 21h18M5 21V7l7-4 7 4v14M9 21v-6h6v6",
    ),
    ContentSource(
        key="GALLERY",
        label="Program Gallery",
        description="A photo grid of extension programs, with a lightbox view.",
        block_template="details/blocks/gallery.html",
        resolve=_resolve_gallery,
        manager_url_name="gallery_photos_list",
        icon_path="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z",
    ),
)

CONTENT_SOURCES = OrderedDict((source.key, source) for source in _SOURCES)

#: Layout codes backed by a registered source. ``PageSection.DATA_LAYOUTS``
#: is derived from this, so a source is never half-registered.
DATA_LAYOUT_KEYS = tuple(CONTENT_SOURCES)


def get_content_source(key):
    """The source bound to a layout code, or ``None`` for a text layout."""
    return CONTENT_SOURCES.get(key or "")


def all_content_sources():
    """Every registered source, in palette order."""
    return list(CONTENT_SOURCES.values())


def orderable_source(key):
    """A source whose items can be dragged into sequence, or ``None``."""
    source = get_content_source(key)
    return source if source and source.is_orderable else None


def resolve_order_model(source):
    """Return the Django model class whose rows ``source`` orders."""
    from django.apps import apps

    app_label, model_name = source.order_model.split(".", 1)
    return apps.get_model(app_label, model_name)
