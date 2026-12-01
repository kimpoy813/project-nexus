"""
Public-facing Services page.
"""

from django.shortcuts import render
from details.models import SitePage
from details.models import WorkflowPhase
from details.views import build_subnav_items, build_visible_blocks
from ..models import Proposal


def _build_status_flow(choices, progress_map):
    return [
        {
            "code": value,
            "label": label,
            "progress": progress_map.get(value, 0),
        }
        for value, label in choices
    ]


def services_home(request):
    """The Services page.

    Everything above Status tracking is now a content block on the page, so its
    copy and data come from ``build_visible_blocks`` via the source registry -
    one query, one renderer, one place to edit. That covers the workflow rings,
    the process accordion, the Template Library, the office forms, and the
    proposal checklist.

    What stays here is what is behaviour rather than copy: the per-status
    progress maps, which also decide which statuses a user may set.
    """
    # Status codes and progress maps stay in the model because they drive real
    # permissions; only the public presentation is admin-editable.
    status_flows = {
        "proposal": (Proposal.ProposalStatus.choices, Proposal.PROPOSAL_PROGRESS_MAP),
        "moa": (Proposal.MOAStatus.choices, Proposal.MOA_PROGRESS_MAP),
        "implementation": (Proposal.ImplementationStatus.choices, Proposal.IMPLEMENTATION_PROGRESS_MAP),
    }

    # Only the status lifecycle still renders these; its cards show each phase's
    # share plus how far its statuses have moved it.
    workflow_phases = []
    for phase in WorkflowPhase.ordered_visible():
        choices_map = status_flows.get(phase.key)
        workflow_phases.append({
            "key": phase.key,
            "label": phase.label,
            "summary": phase.summary,
            "weight_label": phase.weight_label,
            "weight_percent": phase.weight_percent,
            # The ring is announced as an image; the figure drawn inside it is
            # decorative, so the number is never read out twice.
            "ring_label": f"{phase.label}: {phase.weight_percent}% of overall progress",
            "statuses": _build_status_flow(*choices_map) if choices_map else [],
        })

    page = SitePage.get_for(SitePage.Slug.SERVICES)
    visible_blocks = build_visible_blocks(page)

    # Anchors come from the blocks themselves, so a section the office hides or
    # renames cannot leave a dead jump link behind. Only Status tracking is
    # still appended by hand, because it is still part of this view.
    subnav_items = build_subnav_items(visible_blocks)
    if workflow_phases:
        subnav_items.append({"anchor": "status-lifecycle", "label": "Tracking"})

    context = {
        "workflow_phases": workflow_phases,
        "page": page,
        "visible_blocks": visible_blocks,
        "subnav_items": subnav_items,
        "subnav_aria_label": "Services sections",
    }
    return render(request, "services/services_home.html", context)
