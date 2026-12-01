"""
The proposal creation wizard: steps, validation, sharing, and submission.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
import logging
from django.contrib import messages
from django.shortcuts import redirect
from django.shortcuts import render
from django.utils import timezone
from details.models import DynamicFormField
from details.models import DynamicFormResponse
from details.models import DynamicFormTemplate
from details.models import ProposalWizardStepConfig
from ..models import ProgramProject
from ..models import Proposal
from ..models import ProposalAttachment
from ..models import ProposalCommentSummary
from ..models import ProposalGenderIssue
from ..models import ProposalMethodology
from ..models import ProposalOutputOutcome
from ..models import ProposalSDG
from ..models import ProposalSectionComment
from ..models import ProposalSpecificObjective
from ..models import ProposalThrust
from .constants import (
    GENDER_ISSUE_LIST,
    STEP_LABELS,
    THRUST_LIST,
    TOTAL_STEPS,
    UTILITY_MODEL_STEP_NO,
)
from .dynamic_fields import (
    RESEARCH_EXTENSION_TYPES,
    dependency_parent_value as _dependency_parent_value,
    dynamic_field_blocks_submission as _dynamic_field_blocks_submission,
    dynamic_parent_values_from_post as _dynamic_parent_values_from_post,
    dynamic_parent_values_from_saved as _dynamic_parent_values_from_saved,
    native_upload_status as _native_upload_status,
)
from .dynamic_answers import (
    _dynamic_forms_for_proposal_step,
    _is_dynamic_step_complete,
    _proposal_dynamic_requirements_missing,
    _save_dynamic_form_answers,
    _save_step_repeaters,
)
from .helpers import _strip_phase_prefix, _to_int, _to_roman
from .proponents import _update_creator_role, save_step_three_proponents

logger = logging.getLogger(__name__)


def mark_step_completed(proposal, step_no):
    """Record a step as done. Callers flash their own message.

    This used to call ``messages.success(request, ...)`` with no ``request`` in
    scope - ``request`` resolved to the (then imported) ``urllib3.request``
    module, so every "Save & Next" that completed a step raised a TypeError.
    """
    completed = set(proposal.completed_steps or [])
    skipped = set(proposal.skipped_steps or [])
    completed.add(step_no)
    skipped.discard(step_no)
    proposal.completed_steps = sorted(completed)
    proposal.skipped_steps = sorted(skipped)


def mark_step_skipped(proposal, step_no):
    completed = set(proposal.completed_steps or [])
    skipped = set(proposal.skipped_steps or [])
    completed.discard(step_no)
    skipped.add(step_no)
    proposal.completed_steps = sorted(completed)
    proposal.skipped_steps = sorted(skipped)


def unmark_step_completed(proposal, step_no):
    completed = set(proposal.completed_steps or [])
    completed.discard(step_no)
    proposal.completed_steps = sorted(completed)


def _wizard_step_config_map():
    if not ProposalWizardStepConfig.objects.exists():
        from proposals.views.constants import INITIAL_STEP_LABELS
        to_create = []
        for item in INITIAL_STEP_LABELS:
            to_create.append(
                ProposalWizardStepConfig(
                    step_no=item["no"],
                    title=item["title"],
                    description=item["desc"],
                    is_visible=True,
                    is_required=True,
                    display_order=item["no"],
                )
            )
        if to_create:
            ProposalWizardStepConfig.objects.bulk_create(to_create)
        from accounts.views.builders import _seed_default_fields
        try:
            _seed_default_fields()
        except Exception:  # seeding the default fields is an optional convenience
            logger.warning("Could not seed the default wizard fields.", exc_info=True)
    return {item.step_no: item for item in ProposalWizardStepConfig.objects.all()}


def _wizard_steps_in_sequence(visible_only=False, required_only=False):
    qs = ProposalWizardStepConfig.objects.all()
    if visible_only:
        qs = qs.filter(is_visible=True)
    if required_only:
        qs = qs.filter(is_required=True)
    return qs.order_by("display_order", "step_no")


def get_visible_wizard_step_numbers():
    return list(_wizard_steps_in_sequence(visible_only=True).values_list("step_no", flat=True)) or [1]


def get_required_wizard_step_numbers():
    return list(
        _wizard_steps_in_sequence(visible_only=True, required_only=True).values_list(
            "step_no", flat=True
        )
    )


def normalize_wizard_step(step):
    visible = get_visible_wizard_step_numbers()
    if step in visible:
        return step
    ordered = list(_wizard_steps_in_sequence().values_list("step_no", flat=True))
    if step in ordered:
        idx = ordered.index(step)
        for no in ordered[idx + 1:]:
            if no in visible:
                return no
        for no in reversed(ordered[:idx]):
            if no in visible:
                return no
    for no in visible:
        if no >= step:
            return no
    return visible[-1]


def next_visible_wizard_step(step):
    visible = get_visible_wizard_step_numbers()
    try:
        idx = visible.index(step)
    except ValueError:
        return visible[0] if visible else None
    if idx + 1 < len(visible):
        return visible[idx + 1]
    return None


def previous_visible_wizard_step(step):
    visible = get_visible_wizard_step_numbers()
    try:
        idx = visible.index(step)
    except ValueError:
        return None
    if idx > 0:
        return visible[idx - 1]
    return None


def _normalized_mandate_text(text):
    """Collapse whitespace / casing / a trailing period so texts can be compared."""
    return " ".join((text or "").split()).strip().lower().rstrip(".")


def canonical_gender_issue_key(text):
    """Return the mandate key for typed text, or "" when it is not a canonical mandate.

    Gender issues are typed freely now, but the DOCX templates still print the
    four standard mandates as fixed rows; recognising the canonical wording is
    what lets a typed entry tick its own row instead of landing in "Others".
    """
    typed = _normalized_mandate_text(text)
    if not typed:
        return ""

    for key, label in GENDER_ISSUE_LIST:
        if _normalized_mandate_text(label) == typed:
            return key
    return ""


def _is_text_complete(value):
    """A required free-text answer counts as complete once it has content."""
    return bool((value or "").strip())


def _step_one_complete(proposal):
    if not proposal.extension_type or not proposal.scope_type:
        return False
    if proposal.extension_type in RESEARCH_EXTENSION_TYPES and not _is_text_complete(
        proposal.research_title
    ):
        return False
    return True


def _step_two_complete(proposal):
    if not _is_text_complete(proposal.title):
        return False
    if proposal.scope_type == "PROGRAM":
        return proposal.program_projects.exists()
    return True


def _step_three_complete(proposal):
    # At least one proponent, plus whatever the admin-made proponent fields mark
    # as required (the repeatable group's required columns and its minimum row
    # count).
    if not proposal.proponents.exists():
        return False
    return _is_dynamic_step_complete(proposal, 3)


def _utility_model_complete(proposal):
    # Every field is answered; "N/A" is a valid answer for a proposal with no
    # technology or utility model behind it.
    return all(
        _is_text_complete(value)
        for value in (
            proposal.technology_title,
            proposal.utility_model_registration_number,
            proposal.utility_model_description,
        )
    )


def _step_fourteen_complete(proposal):
    """Step 14 needs a general objective and at least one specific objective.

    A program proposal needs one per project it declared, so the objectives
    cannot drift away from the projects that were just listed.
    """
    if not _is_text_complete(proposal.general_objective):
        return False

    if proposal.scope_type == "PROGRAM":
        projects = proposal.program_projects.all()
        if not projects.exists():
            return False
        for project in projects:
            if not proposal.specific_objectives.filter(program_project=project).exists():
                return False
        return True

    return proposal.specific_objectives.filter(program_project__isnull=True).exists()


def _step_nineteen_complete(proposal):
    for key in ("research_abstract_file", "complete_research_file"):
        _visible, required = _native_upload_status(proposal, 19, key)
        if required and not getattr(proposal, key):
            return False
    return _is_dynamic_step_complete(proposal, 19)


def _step_twenty_complete(proposal):
    _visible, required = _native_upload_status(proposal, 20, "certificate_of_completion_file")
    if required and not proposal.certificate_of_completion_file:
        return False
    return _is_dynamic_step_complete(proposal, 20)


# One predicate per step, so "is this step done?" can be read one step at a time
# instead of as a 20-branch function. Steps that only ask for one field share the
# `_is_text_complete` predicate.
_STEP_COMPLETION_RULES = {
    1: _step_one_complete,
    2: _step_two_complete,
    3: _step_three_complete,
    4: lambda proposal: _is_text_complete(proposal.implementing_agency),
    5: lambda proposal: proposal.beneficiaries_count is not None
    and _is_text_complete(proposal.beneficiaries_who),
    6: lambda proposal: proposal.sdg_links.exists() or proposal.thrust_links.exists(),
    UTILITY_MODEL_STEP_NO: _utility_model_complete,
    8: lambda proposal: _is_text_complete(proposal.budgetary_requirement),
    9: lambda proposal: (proposal.sex_male or 0) + (proposal.sex_female or 0) > 0,
    10: lambda proposal: proposal.gender_issue_links.exists(),
    11: lambda proposal: _is_text_complete(proposal.extension_venue),
    12: lambda proposal: _is_text_complete(proposal.rationale_background),
    13: lambda proposal: _is_text_complete(proposal.significance),
    14: _step_fourteen_complete,
    15: lambda proposal: proposal.methodologies.exists(),
    16: lambda proposal: proposal.output_outcomes.exists(),
    17: lambda proposal: bool(proposal.work_plan_file) and bool(proposal.gantt_chart_file),
    18: lambda proposal: bool(proposal.funding_file),
    19: _step_nineteen_complete,
    20: _step_twenty_complete,
}


def is_step_complete(proposal, step):
    """Whether `step` has everything it requires, for the sidebar and gating.

    A step with no rule of its own (a conditional or admin-added step) is
    complete when its dynamic fields are.
    """
    rule = _STEP_COMPLETION_RULES.get(step)
    if rule is None:
        return _is_dynamic_step_complete(proposal, step)
    return rule(proposal)


def build_wizard_steps(proposal, current_step, comment_counts=None):
    completed = set(proposal.completed_steps or [])
    skipped = set(proposal.skipped_steps or [])
    comment_counts = comment_counts or {}
    configs = _wizard_steps_in_sequence(visible_only=True)

    steps = []
    for config in configs:
        no = config.step_no

        if no == current_step:
            state = "current"
        elif no in completed:
            state = "completed"
        elif no in skipped:
            state = "skipped"
        else:
            state = "upcoming"

        ccount = int(comment_counts.get(no, 0) or 0)
        steps.append({
            "no": no,
            "title": config.title,
            "desc": config.description,
            "is_required": config.is_required,
            "state": state,
            "comment_count": ccount,
            "has_comment": ccount > 0,
        })
    return steps


def _build_wizard_context(proposal, step, request_user, comment_counts=None):
    required_steps = set(get_required_wizard_step_numbers())
    completed_required = required_steps.intersection(set(proposal.completed_steps or []))
    progress = int((len(completed_required) / len(required_steps)) * 100) if required_steps else 100
    configs = _wizard_step_config_map()
    step_config = configs.get(step)

    ctx = {
        "proposal": proposal,
        "step": step,
        "total_steps": TOTAL_STEPS,
        "progress": progress,
        "wizard_steps": build_wizard_steps(proposal, step, comment_counts=comment_counts),
        "wizard_step_config": step_config,
    }

    active_cutoff = timezone.now() - timedelta(seconds=45)
    active_editors = (
        proposal.editor_presences
        .select_related("user", "user__profile")
        .filter(last_seen__gte=active_cutoff)
        .exclude(user=request_user)
    )
    ctx["active_editors"] = active_editors
    return ctx



def _sidebar_comment_counts(proposal, current_round):
    """Comments per wizard step, for the sidebar badges.

    Only populated while the proposal is FOR_REVISION: badges are a cue for
    the proponent to act, so they are noise at any other status.
    """
    if not current_round:
        return {}
    if proposal.proposal_status != Proposal.ProposalStatus.FOR_REVISION:
        return {}

    raw_steps = ProposalSectionComment.objects.filter(
        proposal=proposal,
        review_round=current_round,
    ).values_list("step_no", flat=True)

    counts = Counter()
    for raw in raw_steps:
        try:
            step_no = int(raw or 1)
        except (TypeError, ValueError):
            step_no = 1
        counts[step_no] += 1
    return dict(counts)


def _proponent_review_panel(proposal, current_round, step, *, is_proponent):
    """Return ``(review_summary, visible_comments)`` for the read-only panel.

    Reviewers see their own tooling elsewhere; this is what the *proponent*
    sees. Individual comments are only exposed once the proposal has been
    returned FOR_REVISION, so in-progress review notes stay private.
    """
    if not (is_proponent and current_round):
        return None, []

    review_summary = ProposalCommentSummary.objects.filter(
        proposal=proposal,
        review_round=current_round,
        sent_to_proponent=True,
    ).first()

    if proposal.proposal_status != Proposal.ProposalStatus.FOR_REVISION:
        return review_summary, []

    visible_comments = (
        ProposalSectionComment.objects.filter(
            proposal=proposal,
            review_round=current_round,
            step_no=step,
        )
        .select_related("reviewer", "reviewer__profile")
        .order_by("step_no", "created_at")
    )
    return review_summary, visible_comments


# One builder per step, for the same reason the savers are split up: the
# branch for Step 14 should not have to be read next to the branch for Step 9.
# A step with no builder needs nothing beyond the shared context.
def _attach_step_2_context(ctx, proposal):
    if not (proposal.scope_type == "PROGRAM"):
        return

    ctx["program_projects"] = proposal.program_projects.all().order_by("order", "id")


def _attach_step_3_context(ctx, proposal):
    ctx["proponents"] = proposal.proponents.select_related("user").all().order_by("id")
    if proposal.scope_type == "PROGRAM":
        ctx["program_projects"] = proposal.program_projects.select_related("leader_user").all().order_by("order", "id")


def _attach_step_6_context(ctx, proposal):
    # The same goals the SDG block publishes. One list means renaming a
    # goal in the builder renames it in this checklist too, instead of the
    # two drifting apart.
    from details.models import SustainableDevelopmentGoal

    ctx["sdgs"] = SustainableDevelopmentGoal.as_choices()
    ctx["thrusts"] = THRUST_LIST
    ctx["selected_sdg_codes"] = set(
        proposal.sdg_links.values_list("sdg_code", flat=True)
    )
    ctx["selected_thrust_names"] = set(
        proposal.thrust_links.values_list("thrust_name", flat=True)
    )


def _attach_utility_model_context(ctx, proposal):
    ctx["technology_title"] = proposal.technology_title or ""
    ctx["utility_model_registration_number"] = proposal.utility_model_registration_number or ""
    ctx["utility_model_description"] = proposal.utility_model_description or ""


def _attach_step_8_context(ctx, proposal):
    ctx["budgetary_requirement"] = proposal.budgetary_requirement or ""


def _attach_step_9_context(ctx, proposal):
    ctx["sex_total"] = (proposal.sex_male or 0) + (proposal.sex_female or 0)


def _attach_step_10_context(ctx, proposal):
    ctx["gender_issues"] = list(
        proposal.gender_issue_links.values_list("issue_label", flat=True)
    )


def _attach_step_11_context(ctx, proposal):
    ctx["estimated_month"] = proposal.estimated_month or ""
    ctx["estimated_year"] = proposal.estimated_year or ""
    ctx["extension_venue"] = proposal.extension_venue or ""
    ctx["month_choices"] = [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]


def _attach_step_12_context(ctx, proposal):
    ctx["rationale_background"] = proposal.rationale_background or ""


def _attach_step_13_context(ctx, proposal):
    ctx["significance"] = proposal.significance or ""


def _attach_step_14_context(ctx, proposal):
    ctx["general_objective"] = proposal.general_objective or ""
    if proposal.scope_type == "PROGRAM":
        projects = proposal.program_projects.all().order_by("order", "id")
        ctx["program_projects"] = projects
        ctx["project_objectives_map"] = {
            prj.id: list(
                proposal.specific_objectives.filter(program_project=prj)
                .values_list("objective", flat=True)
            )
            for prj in projects
        }
    else:
        ctx["specific_objectives"] = list(
            proposal.specific_objectives.filter(program_project__isnull=True)
            .values_list("objective", flat=True)
        )


def _attach_step_15_context(ctx, proposal):
    ctx["methodologies"] = list(proposal.methodologies.values_list("item", flat=True))


def _attach_step_16_context(ctx, proposal):
    ctx["output_outcomes"] = list(proposal.output_outcomes.values_list("item", flat=True))


def _attach_step_17_context(ctx, proposal):
    ctx["existing_attachments"] = proposal.attachments.filter(
        category=ProposalAttachment.Category.DETAILS_OF_ACTIVITIES
    ).order_by("id")
    if proposal.scope_type == "PROGRAM":
        ctx["program_projects"] = proposal.program_projects.all().order_by("order", "id")


def _attach_step_18_context(ctx, proposal):
    ctx["existing_funding_attachments"] = proposal.attachments.filter(
        category=ProposalAttachment.Category.OTHER
    ).order_by("id")


def _attach_step_19_context(ctx, proposal):
    step_fields = ctx.get("step_fields") or {}
    show_abstract, abstract_required = _native_upload_status(
        proposal,
        19,
        "research_abstract_file",
        step_fields.get("research_abstract_file"),
    )
    show_complete, complete_required = _native_upload_status(
        proposal,
        19,
        "complete_research_file",
        step_fields.get("complete_research_file"),
    )
    ctx["show_research_abstract"] = show_abstract
    ctx["research_abstract_required"] = abstract_required
    ctx["show_complete_research"] = show_complete
    ctx["complete_research_required"] = complete_required
    ctx["requires_abstract"] = show_abstract or show_complete


def _attach_step_20_context(ctx, proposal):
    step_fields = ctx.get("step_fields") or {}
    show_cert, cert_required = _native_upload_status(
        proposal,
        20,
        "certificate_of_completion_file",
        step_fields.get("certificate_of_completion_file"),
    )
    ctx["requires_certificate"] = show_cert
    ctx["certificate_required"] = cert_required


_STEP_CONTEXT_BUILDERS = {
    2: _attach_step_2_context,
    3: _attach_step_3_context,
    6: _attach_step_6_context,
    UTILITY_MODEL_STEP_NO: _attach_utility_model_context,
    8: _attach_step_8_context,
    9: _attach_step_9_context,
    10: _attach_step_10_context,
    11: _attach_step_11_context,
    12: _attach_step_12_context,
    13: _attach_step_13_context,
    14: _attach_step_14_context,
    15: _attach_step_15_context,
    16: _attach_step_16_context,
    17: _attach_step_17_context,
    18: _attach_step_18_context,
    19: _attach_step_19_context,
    20: _attach_step_20_context,
}


def _add_step_context_for_get(ctx, proposal, step):
    """Attach the per-step data the wizard templates need on GET."""
    builder = _STEP_CONTEXT_BUILDERS.get(step)
    if builder is not None:
        builder(ctx, proposal)
    return ctx


def _handle_save_comment(request, proposal, step, current_round, reviewer_role):
    """Persist a reviewer's comment for one wizard step.

    One comment per reviewer per step per round: re-submitting updates the
    existing row rather than adding another. Always returns a redirect.
    """
    comment_text = (request.POST.get("comment") or "").strip()
    if not comment_text:
        messages.error(request, "Comment cannot be empty.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=step)

    existing_step_comment = ProposalSectionComment.objects.filter(
        proposal=proposal,
        review_round=current_round,
        reviewer=request.user,
        step_no=step,
    ).first()

    if existing_step_comment:
        existing_step_comment.comment = comment_text
        existing_step_comment.reviewer_role = reviewer_role
        existing_step_comment.save(update_fields=["comment", "reviewer_role"])
        messages.success(request, f"Your comment for Step {step} was updated.")
    else:
        ProposalSectionComment.objects.create(
            proposal=proposal,
            review_round=current_round,
            reviewer=request.user,
            reviewer_role=reviewer_role,
            step_no=step,
            comment=comment_text,
        )
        messages.success(request, f"Your comment for Step {step} was saved.")

    if proposal.proposal_status == Proposal.ProposalStatus.SUBMITTED_FOR_REVIEW:
        proposal.mark_in_review(review_level=proposal.review_level or Proposal.ReviewLevel.DEPARTMENT)

    return redirect("proposal_wizard", proposal_id=proposal.id, step=step)

# ---------------------------------------------------------------------------
# Wizard step savers
#
# `proposal_wizard` used to hold one ~340-line `if/elif step == N:` chain for
# the POST body of all 20 steps. Each branch is now its own function, so a step
# can be read (and changed) without holding the other 19 in your head. The
# dispatch table keeps the behaviour identical: exactly one saver runs per
# request, and only steps 1 and 3 can stop the request early.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _WizardSubmission:
    """The request state a step saver may need, so all savers share a signature."""

    request: object
    proposal: object
    step: int
    action: str
    ctx: dict
    template: str
    missing: list


# Steps whose only job is "store one trimmed text field", so they share a
# saver instead of carrying four near-identical copies of the same two lines.
_SINGLE_TEXT_STEPS = {
    4: "implementing_agency",
    8: "budgetary_requirement",
    12: "rationale_background",
    13: "significance",
}


def _save_text_field(sub: "_WizardSubmission"):
    """Save the single text field that `sub.step` edits."""
    request, proposal = sub.request, sub.proposal
    field_name = _SINGLE_TEXT_STEPS[sub.step]

    setattr(proposal, field_name, (request.POST.get(field_name) or "").strip())
    proposal.save(update_fields=[field_name])


def _identity_step_errors(proposal, ctx, action):
    """The messages that block saving Step 1; empty when it may be saved.

    Values are checked against the same configured choices the UI renders, so a
    forged value (or an old tuple-string chip value) never becomes a persisted
    lifecycle code. Nothing is saved on an invalid submission.
    """
    errors = []
    for key, defaults in (
        ("extension_type", Proposal.ExtensionType.choices),
        ("scope_type", Proposal.ScopeType.choices),
    ):
        field = ctx["step_fields"].get(key)
        choices = field.parsed_choices if field else []
        allowed = {item["value"] for item in choices} if choices else {value for value, _ in defaults}
        value = getattr(proposal, key)
        label = field.label if field else key.replace("_", " ").title()
        if (value and value not in allowed) or (not value and action == "next"):
            errors.append(f"Choose a valid {label.lower()}.")

    if (
        proposal.extension_type in RESEARCH_EXTENSION_TYPES
        and not proposal.research_title
        and action == "next"
    ):
        errors.append("Research Title is required for research-based extension type.")
    return errors


def _resolve_proposal_format(proposal, requested_format):
    """The format the office requires for the chosen extension type.

    Community-based proposals are always Training Design; request-based
    proponents may choose either; research-based proposals use Extension
    Proposal as before.
    """
    if proposal.extension_type == "COMMUNITY_BASED":
        return "TRAINING_DESIGN"
    if proposal.extension_type in RESEARCH_EXTENSION_TYPES:
        return "EXTENSION_PROPOSAL"
    if proposal.extension_type == "REQUEST_BASED":
        if requested_format in {"EXTENSION_PROPOSAL", "TRAINING_DESIGN"}:
            return requested_format
        return proposal.proposal_format or "TRAINING_DESIGN"
    return ""


def _save_identity_step(sub: "_WizardSubmission"):
    """Step 1: extension type, scope, research title and format."""
    request, proposal, step, action = sub.request, sub.proposal, sub.step, sub.action
    ctx, template = sub.ctx, sub.template

    proposal.extension_type = request.POST.get("extension_type", "").strip()
    proposal.scope_type = request.POST.get("scope_type", "").strip()
    proposal.research_title = request.POST.get("research_title", "").strip()

    errors = _identity_step_errors(proposal, ctx, action)
    if errors:
        ctx["step1_errors"] = errors
        return render(request, template, ctx)

    proposal.proposal_format = _resolve_proposal_format(
        proposal, (request.POST.get("proposal_format") or "").strip()
    )

    research_title = (request.POST.get("research_title") or "").strip()
    proposal.research_title = research_title if proposal.extension_type in RESEARCH_EXTENSION_TYPES else ""

    if proposal.extension_type in RESEARCH_EXTENSION_TYPES and not research_title and action != "skip":
        messages.error(request, "Research Title is required for research-based extension type.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=1)

    proposal.save(update_fields=["extension_type", "proposal_format", "scope_type", "research_title"])
    for conditional_step in (19, 20):
        if conditional_step in (proposal.completed_steps or []) and not is_step_complete(
            proposal, conditional_step
        ):
            unmark_step_completed(proposal, conditional_step)
    _update_creator_role(proposal)


def _save_title_step(sub: "_WizardSubmission"):
    """Step 2: the proposal title and the program's project rows."""
    request, proposal = sub.request, sub.proposal

    proposal.title = (request.POST.get("title") or "").strip()
    proposal.save(update_fields=["title"])

    if proposal.scope_type == "PROGRAM":
        raw_ids = request.POST.getlist("project_id[]")
        raw_titles = request.POST.getlist("project_titles[]")

        max_len = max(len(raw_ids), len(raw_titles), 0)
        raw_ids += [""] * (max_len - len(raw_ids))
        raw_titles += [""] * (max_len - len(raw_titles))

        existing = {str(p.id): p for p in proposal.program_projects.all()}
        keep_db_ids = []
        to_update = []
        to_create = []

        for i in range(max_len):
            pid = (raw_ids[i] or "").strip()
            clean_title = _strip_phase_prefix(raw_titles[i])

            if not clean_title:
                continue

            order_no = len(keep_db_ids) + len(to_create) + 1
            stored_title = f"Phase {_to_roman(order_no)} {clean_title}"

            if pid and pid in existing:
                prj = existing[pid]
                prj.title = stored_title
                prj.order = order_no
                to_update.append(prj)
                keep_db_ids.append(prj.id)
            else:
                to_create.append(
                    ProgramProject(
                        proposal=proposal,
                        title=stored_title,
                        order=order_no,
                    )
                )

        proposal.program_projects.exclude(id__in=keep_db_ids).delete()

        if to_update:
            ProgramProject.objects.bulk_update(to_update, ["title", "order"])
        if to_create:
            ProgramProject.objects.bulk_create(to_create)


def _save_proponents_step(sub: "_WizardSubmission"):
    """Step 3: the proponent group."""
    request, proposal, step, action = sub.request, sub.proposal, sub.step, sub.action
    step_missing = sub.missing

    step_missing.extend(save_step_three_proponents(proposal, request))

    if action in ("add_member", "save_members"):
        if is_step_complete(proposal, step):
            mark_step_completed(proposal, step)
        else:
            unmark_step_completed(proposal, step)

        proposal.save(update_fields=["completed_steps", "skipped_steps"])
        if step_missing:
            messages.error(
                request,
                "Saved, but some required proponent details are still missing: "
                + "; ".join(step_missing[:5]),
            )
        else:
            messages.success(request, "Members updated.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=3)


def _save_beneficiaries_step(sub: "_WizardSubmission"):
    """Step 5: beneficiaries and the participant counts."""
    request, proposal = sub.request, sub.proposal

    raw_beneficiaries = request.POST.get("beneficiaries_count")
    proposal.beneficiaries_count = _to_int(raw_beneficiaries, default=None)
    if proposal.beneficiaries_count == 0 and (raw_beneficiaries or "").strip() == "":
        proposal.beneficiaries_count = None
    proposal.beneficiaries_who = (request.POST.get("beneficiaries_who") or "").strip()

    # The terminal report asks for a matrix of the ISPSC students and
    # faculty involved (separate from the community beneficiaries), and the
    # Programs directory publishes the same split. Both are optional: an
    # activity with no students simply leaves that box blank.
    participant_fields = [
        "student_participants",
        "faculty_participants",
        "research_staff_participants",
    ]
    for field in participant_fields:
        raw_value = request.POST.get(field)
        if raw_value is None:
            continue
        value = _to_int(raw_value, default=None)
        setattr(proposal, field, None if value == 0 and not raw_value.strip() else value)

    proposal.save(
        update_fields=["beneficiaries_count", "beneficiaries_who", *participant_fields]
    )


def _save_sdg_step(sub: "_WizardSubmission"):
    """Step 6: the SDG and thrust tags."""
    request, proposal = sub.request, sub.proposal

    sdg_codes = request.POST.getlist("sdg_codes")
    thrust_names = request.POST.getlist("thrust_names")

    ProposalSDG.objects.filter(proposal=proposal).delete()
    ProposalThrust.objects.filter(proposal=proposal).delete()

    for code in sdg_codes:
        code = (code or "").strip()
        if code:
            ProposalSDG.objects.create(
                proposal=proposal,
                sdg_code=code,
            )

    for name in thrust_names:
        name = (name or "").strip()
        if name:
            ProposalThrust.objects.create(
                proposal=proposal,
                thrust_name=name,
            )


def _save_utility_model_step(sub: "_WizardSubmission"):
    """The conditional utility-model step."""
    request, proposal = sub.request, sub.proposal

    proposal.technology_title = (request.POST.get("technology_title") or "").strip()
    proposal.utility_model_registration_number = (
        request.POST.get("utility_model_registration_number") or ""
    ).strip()
    proposal.utility_model_description = (request.POST.get("utility_model_description") or "").strip()
    proposal.save(update_fields=[
        "technology_title",
        "utility_model_registration_number",
        "utility_model_description",
    ])


def _save_sex_counts_step(sub: "_WizardSubmission"):
    """Step 9: the sex-disaggregated counts."""
    request, proposal = sub.request, sub.proposal

    proposal.sex_male = _to_int(request.POST.get("sex_male"))
    proposal.sex_female = _to_int(request.POST.get("sex_female"))
    proposal.save(update_fields=["sex_male", "sex_female"])


def _save_gender_issues_step(sub: "_WizardSubmission"):
    """Step 10: the gendered-issue tags."""
    request, proposal = sub.request, sub.proposal

    proposal.gender_issue_links.all().delete()

    for item in request.POST.getlist("gender_issues[]"):
        item = (item or "").strip()
        if not item:
            continue

        ProposalGenderIssue.objects.create(
            proposal=proposal,
            issue_key=canonical_gender_issue_key(item),
            issue_label=item,
        )


def _save_schedule_step(sub: "_WizardSubmission"):
    """Step 11: estimated schedule and venue."""
    request, proposal = sub.request, sub.proposal

    estimated_month = (request.POST.get("estimated_month") or "").strip()
    estimated_year_raw = (request.POST.get("estimated_year") or "").strip()
    extension_venue = (request.POST.get("extension_venue") or "").strip()

    proposal.estimated_month = estimated_month or ""
    proposal.estimated_year = int(estimated_year_raw) if estimated_year_raw.isdigit() else None
    proposal.extension_venue = extension_venue
    proposal.save(update_fields=["estimated_month", "estimated_year", "extension_venue"])


def _save_objectives_step(sub: "_WizardSubmission"):
    """Step 14: the general and specific objectives."""
    request, proposal = sub.request, sub.proposal

    proposal.general_objective = (request.POST.get("general_objective") or "").strip()
    proposal.save(update_fields=["general_objective"])

    proposal.specific_objectives.all().delete()

    if proposal.scope_type == "PROGRAM":
        for prj in proposal.program_projects.all():
            objectives = request.POST.getlist(f"specific_objectives_{prj.id}[]")
            for obj in objectives:
                obj = (obj or "").strip()
                if obj:
                    ProposalSpecificObjective.objects.create(
                        proposal=proposal,
                        program_project=prj,
                        objective=obj,
                    )
    else:
        objectives = request.POST.getlist("specific_objectives[]")
        for obj in objectives:
            obj = (obj or "").strip()
            if obj:
                ProposalSpecificObjective.objects.create(
                    proposal=proposal,
                    program_project=None,
                    objective=obj,
                )


def _save_methodologies_step(sub: "_WizardSubmission"):
    """Step 15: the methodology list."""
    request, proposal = sub.request, sub.proposal

    proposal.methodologies.all().delete()
    for item in request.POST.getlist("methodologies[]"):
        item = (item or "").strip()
        if item:
            ProposalMethodology.objects.create(proposal=proposal, item=item)


def _save_outputs_step(sub: "_WizardSubmission"):
    """Step 16: the output/outcome list."""
    request, proposal = sub.request, sub.proposal

    proposal.output_outcomes.all().delete()
    for item in request.POST.getlist("output_outcomes[]"):
        item = (item or "").strip()
        if item:
            ProposalOutputOutcome.objects.create(proposal=proposal, item=item)


def _save_activity_details_step(sub: "_WizardSubmission"):
    """Step 17: work plan, gantt chart and attachments."""
    request, proposal = sub.request, sub.proposal

    remove_attachment_ids = request.POST.getlist("remove_attachment_ids")
    if remove_attachment_ids:
        ProposalAttachment.objects.filter(
            proposal=proposal,
            category=ProposalAttachment.Category.DETAILS_OF_ACTIVITIES,
            id__in=remove_attachment_ids,
        ).delete()

    changed_fields = []
    if request.FILES.get("work_plan_file"):
        proposal.work_plan_file = request.FILES["work_plan_file"]
        changed_fields.append("work_plan_file")

    if request.FILES.get("gantt_chart_file"):
        proposal.gantt_chart_file = request.FILES["gantt_chart_file"]
        changed_fields.append("gantt_chart_file")

    if changed_fields:
        proposal.save(update_fields=changed_fields)

    for f in request.FILES.getlist("attachment_files"):
        if f:
            ProposalAttachment.objects.create(
                proposal=proposal,
                file=f,
                category=ProposalAttachment.Category.DETAILS_OF_ACTIVITIES,
                label=getattr(f, "name", ""),
            )


def _save_funding_step(sub: "_WizardSubmission"):
    """Step 18: the funding file."""
    request, proposal = sub.request, sub.proposal

    if request.FILES.get("funding_file"):
        proposal.funding_file = request.FILES["funding_file"]
        proposal.save(update_fields=["funding_file"])


def _save_research_files_step(sub: "_WizardSubmission"):
    """Step 19: the research documents."""
    request, proposal, ctx, step_missing = sub.request, sub.proposal, sub.ctx, sub.missing

    changed_fields = []
    if request.FILES.get("research_abstract_file"):
        proposal.research_abstract_file = request.FILES["research_abstract_file"]
        changed_fields.append("research_abstract_file")
    if request.FILES.get("complete_research_file"):
        proposal.complete_research_file = request.FILES["complete_research_file"]
        changed_fields.append("complete_research_file")
    if changed_fields:
        proposal.save(update_fields=changed_fields)
    for field_key, default_label in (
        ("research_abstract_file", "Research Abstract File"),
        ("complete_research_file", "Complete Research File"),
    ):
        mirror = ctx["step_fields"].get(field_key)
        if mirror is None:
            _vis, req = _native_upload_status(proposal, 19, field_key, None)
            if req and not getattr(proposal, field_key):
                step_missing.append(default_label)


def _save_certificate_step(sub: "_WizardSubmission"):
    """Step 20: the certificate of completion."""
    request, proposal, ctx, step_missing = sub.request, sub.proposal, sub.ctx, sub.missing

    if request.FILES.get("certificate_of_completion_file"):
        proposal.certificate_of_completion_file = request.FILES["certificate_of_completion_file"]
        proposal.save(update_fields=["certificate_of_completion_file"])
    mirror = ctx["step_fields"].get("certificate_of_completion_file")
    if mirror is None:
        _vis, req = _native_upload_status(
            proposal, 20, "certificate_of_completion_file", None
        )
        if req and not proposal.certificate_of_completion_file:
            step_missing.append("Certificate of Completion File")

# Exactly one entry runs per request; a step that is not listed (a conditional
# step, or a number past the end of the wizard) saves nothing, as before.
_WIZARD_STEP_SAVERS = {
    1: _save_identity_step,
    2: _save_title_step,
    3: _save_proponents_step,
    5: _save_beneficiaries_step,
    6: _save_sdg_step,
    UTILITY_MODEL_STEP_NO: _save_utility_model_step,
    9: _save_sex_counts_step,
    10: _save_gender_issues_step,
    11: _save_schedule_step,
    14: _save_objectives_step,
    15: _save_methodologies_step,
    16: _save_outputs_step,
    17: _save_activity_details_step,
    18: _save_funding_step,
    19: _save_research_files_step,
    20: _save_certificate_step,
}


def _reject_disallowed_post(request, proposal, step, action, can_edit, can_comment):
    """Refuse a POST the user may not make, or return ``None`` to continue.

    Commenting and editing are separate permissions, and a proposal that is
    locked outside drafting can still be read but not written.
    """
    if action == "save_comment":
        if not can_comment:
            messages.error(request, "You are not allowed to comment on this proposal.")
            return redirect("proposal_wizard", proposal_id=proposal.id, step=step)
        return None

    if not can_edit:
        messages.error(request, "You can review this proposal, but you cannot edit it.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=step)

    editable_statuses = {
        Proposal.ProposalStatus.DRAFTING,
        Proposal.ProposalStatus.FOR_REVISION,
    }
    if proposal.is_locked and proposal.proposal_status not in editable_statuses:
        messages.warning(request, "This proposal is currently locked for editing.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=step)
    return None


def _step_template_name(step):
    """The step's own template, or the dynamic shell when it has none."""
    template = f"services/wizard/step_{step}.html"
    from django.template.loader import select_template

    try:
        select_template([template])
    except Exception:
        # A step with no template of its own is rendered by the dynamic form
        # shell; TemplateDoesNotExist is the expected path, not an error.
        logger.debug("No template for wizard step %s; using the dynamic shell.", step)
        return "services/wizard/step_dynamic.html"
    return template


def _finish_wizard_post(request, proposal, step, action, step_missing):
    """Save what every step shares, then return where the proponent goes next.

    Repeaters and admin-made dynamic fields belong to no single step saver, so
    they are saved here for all of them; the completion flags and the redirect
    follow the same rules whatever the step was.
    """
    step_missing.extend(_save_step_repeaters(proposal, step, request, request.user))
    dynamic_missing = step_missing + _save_dynamic_form_answers(proposal, step, request.user, request)
    if action == "next" and dynamic_missing:
        unmark_step_completed(proposal, step)
        proposal.save(update_fields=["completed_steps", "skipped_steps"])
        messages.error(
            request,
            "Please complete the required field(s): " + "; ".join(dynamic_missing[:5]),
        )
        return redirect("proposal_wizard", proposal_id=proposal.id, step=step)

    if action == "back":
        return redirect("proposal_wizard", proposal_id=proposal.id, step=previous_visible_wizard_step(step) or step)

    if action == "skip":
        mark_step_skipped(proposal, step)
        proposal.save(update_fields=["completed_steps", "skipped_steps"])
        next_step = next_visible_wizard_step(step)
        if not next_step and is_step_complete(proposal, step):
            messages.info(request, "Skipped.")
            return redirect("proposal_submit", proposal_id=proposal.id)
        messages.info(request, "Skipped.")
        return redirect("proposal_wizard", proposal_id=proposal.id, step=next_step or step)

    if is_step_complete(proposal, step):
        mark_step_completed(proposal, step)
    else:
        unmark_step_completed(proposal, step)

    proposal.save(update_fields=["completed_steps", "skipped_steps"])

    next_step = next_visible_wizard_step(step)
    if not next_step:
        messages.success(request, "All visible required steps completed.")
        return redirect("proposal_submit", proposal_id=proposal.id)

    messages.success(request, "Draft saved.")
    return redirect("proposal_wizard", proposal_id=proposal.id, step=next_step)


def _save_wizard_step(sub: "_WizardSubmission"):
    """Persist the posted body of `sub.step`.

    Returns a response when the step refuses the submission (Step 1 validation,
    the Step 3 "add member" round-trip); returns ``None`` to let the shared
    completion checks below run.
    """
    if sub.step in _SINGLE_TEXT_STEPS:
        _save_text_field(sub)
        return None

    saver = _WIZARD_STEP_SAVERS.get(sub.step)
    if saver is None:
        return None
    return saver(sub)
