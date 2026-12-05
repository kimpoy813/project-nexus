from datetime import timedelta
import math
import uuid

from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone


def _round_half_up(value):
    """Round to the nearest whole percent with halves going up.

    Python's ``round()`` uses banker's rounding, so a redistributed weight such
    as 62.5% would display as 62% and look like it disagrees with the published
    phase weights.
    """
    return int(math.floor(value + 0.5))


class SexDisaggregatedMixin(models.Model):
    """Participant counts split by sex, shared by the proposal and its profiling.

    Both models used to carry the same ``sex_male + sex_female`` expression.
    """

    class Meta:
        abstract = True

    @property
    def sex_total(self):
        return (self.sex_male or 0) + (self.sex_female or 0)


class Proposal(SexDisaggregatedMixin, models.Model):
    class OverallStatus(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        ACTIVE = "ACTIVE", "In Progress"
        COMPLETED = "COMPLETED", "Extension Completed"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    class ProposalStatus(models.TextChoices):
        DRAFTING = "DRAFTING", "Drafting"
        SUBMITTED_FOR_REVIEW = "SUBMITTED_FOR_REVIEW", "Submitted for Review"
        IN_REVIEW = "IN_REVIEW", "In Review"
        REVIEW_SUMMARY_ISSUED = "REVIEW_SUMMARY_ISSUED", "Review Summary Issued"
        FOR_REVISION = "FOR_REVISION", "For Revision"
        READY_FOR_PRINTING = "READY_FOR_PRINTING", "Ready to Print"
        FOR_SUBMISSION_AND_UPLOAD = "FOR_SUBMISSION_AND_UPLOAD", "Submission & Uploading of the Proposal"
        APPROVED = "APPROVED", "Approved / Claiming"
        COMPLETED = "COMPLETED", "Proposal Completed"

    class MOAStatus(models.TextChoices):
        NOT_REQUIRED = "NOT_REQUIRED", "Not Required"
        NOT_STARTED = "NOT_STARTED", "Not Started"
        DRAFT = "DRAFT", "Drafting"
        LEGAL_REVIEW = "LEGAL_REVIEW", "Legal Review"
        FOR_REVISION = "FOR_REVISION", "Under Revision"
        CERTIFICATION_READY = "CERTIFICATION_READY", "Certification Ready"
        AGENDA_AND_PRESENTATION = "AGENDA_AND_PRESENTATION", "Agenda Brief & Presentation"
        COMPLETED = "COMPLETED", "MOA Completed"

    class ImplementationStatus(models.TextChoices):
        NOT_STARTED = "NOT_STARTED", "Not Started"
        # Kept for older records; the active tracker now starts at the
        # approved activity implementation stage after MOA completion.
        PREPARATION = "PREPARATION", "Preparation"
        IMPLEMENTATION = "IMPLEMENTATION", "Implementation of Extension Activity"
        POST_ACTIVITY_REPORT = "POST_ACTIVITY_REPORT", "Post-Extension Activity Report Submission"
        TERMINAL_REPORT = "TERMINAL_REPORT", "Extension Progress Report"
        MONITORING = "MONITORING", "Monitoring and Evaluation"
        REVISION = "REVISION", "Summary of Comments and Actions Taken"
        COMPLETED = "COMPLETED", "Final Evaluation and Documentation"

    class ExtensionType(models.TextChoices):
        RESEARCH_FACULTY = "RESEARCH_FACULTY", "Research-based (Faculty)"
        RESEARCH_STUDENT = "RESEARCH_STUDENT", "Research-based (Student)"
        REQUEST_BASED = "REQUEST_BASED", "Request-based"
        COMMUNITY_BASED = "COMMUNITY_BASED", "Community-based"

    class ScopeType(models.TextChoices):
        PROGRAM = "PROGRAM", "Program"
        PROJECT = "PROJECT", "Project"
        ACTIVITY = "ACTIVITY", "Activity only"

    class ProposalFormat(models.TextChoices):
        EXTENSION_PROPOSAL = "EXTENSION_PROPOSAL", "Extension Proposal"
        TRAINING_DESIGN = "TRAINING_DESIGN", "Training Design"

    class ReviewLevel(models.TextChoices):
        DEPARTMENT = "DEPARTMENT", "Department"
        CAMPUS = "CAMPUS", "Campus"
        DIRECTOR = "DIRECTOR", "Director"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="proposals_created",
    )

    campus = models.CharField(max_length=120, blank=True, default="")
    college = models.CharField(max_length=120, blank=True, default="")
    department = models.CharField(max_length=120, blank=True, default="")

    status = models.CharField(
        max_length=20,
        choices=OverallStatus.choices,
        default=OverallStatus.DRAFT,
    )
    proposal_status = models.CharField(
        max_length=40,
        choices=ProposalStatus.choices,
        default=ProposalStatus.DRAFTING,
    )
    moa_status = models.CharField(
        max_length=30,
        choices=MOAStatus.choices,
        default=MOAStatus.NOT_STARTED,
    )
    implementation_status = models.CharField(
        max_length=30,
        choices=ImplementationStatus.choices,
        default=ImplementationStatus.NOT_STARTED,
    )
    review_level = models.CharField(
        max_length=20,
        choices=ReviewLevel.choices,
        blank=True,
        default="",
    )

    current_step = models.PositiveSmallIntegerField(default=1)
    is_legacy = models.BooleanField(default=False, help_text="True if this is a pre-website legacy proposal.")
    legacy_proposal_file = models.FileField(upload_to="legacy_proposals/", blank=True, null=True, help_text="The original uploaded proposal document.")
    completed_steps = models.JSONField(default=list, blank=True)
    skipped_steps = models.JSONField(default=list, blank=True)
    last_saved_at = models.DateTimeField(auto_now=True)

    highest_proposal_progress = models.PositiveSmallIntegerField(default=0)
    highest_moa_progress = models.PositiveSmallIntegerField(default=0)
    highest_implementation_progress = models.PositiveSmallIntegerField(default=0)

    requires_moa = models.BooleanField(default=True)

    # Stores the last-submitted values of the guided MOA drafting form
    # (partner institution details, objectives, obligations, IP/funding/term
    # terms, etc.) so the form can be re-opened and the generated .docx can
    # be regenerated/edited later.
    moa_draft_data = models.JSONField(default=dict, blank=True)
    moa_draft_file = models.FileField(
        upload_to="proposal_files/moa_drafts/",
        blank=True,
        null=True,
    )

    # --- MOA draft fields (guided wizard storage) ---
    moa_title = models.CharField(max_length=255, blank=True, default="")
    moa_reference_no = models.CharField(max_length=100, blank=True, default="")

    moa_start_date = models.DateField(null=True, blank=True)
    moa_end_date = models.DateField(null=True, blank=True)

    moa_purpose = models.TextField(blank=True, default="")
    moa_background = models.TextField(blank=True, default="")

    moa_party_one_name = models.CharField(max_length=255, blank=True, default="")
    moa_party_one_representative = models.CharField(max_length=255, blank=True, default="")

    moa_party_two_name = models.CharField(max_length=255, blank=True, default="")
    moa_party_two_representative = models.CharField(max_length=255, blank=True, default="")

    moa_signatories_notes = models.TextField(blank=True, default="")

    moa_obligations = models.TextField(blank=True, default="")
    moa_deliverables = models.TextField(blank=True, default="")
    moa_confidentiality = models.TextField(blank=True, default="")

    extension_type = models.CharField(
        max_length=40,
        choices=ExtensionType.choices,
        blank=True,
        default="",
    )
    proposal_format = models.CharField(
        max_length=30,
        choices=ProposalFormat.choices,
        blank=True,
        default="",
        help_text=(
            "Community-based extensions must use Training Design. Request-based "
            "extensions may use Training Design or the Extension Proposal format."
        ),
    )
    scope_type = models.CharField(
        max_length=20,
        choices=ScopeType.choices,
        blank=True,
        default="",
    )

    research_title = models.CharField(max_length=300, blank=True, default="")
    title = models.CharField(max_length=300, blank=True, default="")

    implementing_agency = models.CharField(max_length=255, blank=True, default="")
    budgetary_requirement = models.CharField(max_length=255, blank=True, default="")

    # Utility Model step. Every field is answered; proponents write "N/A"
    # when the proposal has no technology or utility model behind it.
    technology_title = models.CharField(
        max_length=300,
        blank=True,
        default="",
        help_text="Utility Model step: title of the technology (N/A if not applicable).",
    )
    utility_model_registration_number = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Utility Model step: utility model registration number (N/A if not applicable).",
    )
    utility_model_description = models.TextField(
        blank=True,
        default="",
        help_text="Utility Model step: description of the utility model (N/A if not applicable).",
    )

    beneficiaries_count = models.PositiveIntegerField(null=True, blank=True)
    beneficiaries_who = models.TextField(blank=True, default="")

    # Participant split, as the terminal report requires (a separate matrix for
    # ISPSC students and faculty) and as the Programs directory displays.
    student_participants = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="ISPSC students involved, when the activity involved students.",
    )
    faculty_participants = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="ISPSC faculty involved.",
    )
    research_staff_participants = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="RDE / research staff involved.",
    )

    estimated_month = models.CharField(max_length=20, blank=True, default="")
    estimated_year = models.PositiveIntegerField(null=True, blank=True)
    extension_venue = models.CharField(max_length=255, blank=True, default="")

    rationale_background = models.TextField(blank=True, default="")
    significance = models.TextField(blank=True, default="")
    general_objective = models.TextField(blank=True, default="")

    sex_male = models.PositiveIntegerField(default=0, blank=True)
    sex_female = models.PositiveIntegerField(default=0, blank=True)
    work_plan_file = models.FileField(
        upload_to="proposal_files/work_plans/",
        blank=True,
        null=True,
    )
    gantt_chart_file = models.FileField(
        upload_to="proposal_files/gantt_charts/",
        blank=True,
        null=True,
    )
    funding_file = models.FileField(
        upload_to="proposal_files/funding/",
        blank=True,
        null=True,
    )
    research_abstract_file = models.FileField(
        upload_to="proposal_files/research_abstracts/",
        blank=True,
        null=True,
    )
    complete_research_file = models.FileField(
        upload_to="proposal_files/complete_research/",
        blank=True,
        null=True,
    )
    certificate_of_completion_file = models.FileField(
        upload_to="proposal_files/certificates_of_completion/",
        blank=True,
        null=True,
    )

    is_locked = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    year = models.PositiveIntegerField(null=True, blank=True)

    letter_of_award_released_at = models.DateTimeField(null=True, blank=True)
    endorsement_released_at = models.DateTimeField(null=True, blank=True)
    extension_agreement_released_at = models.DateTimeField(null=True, blank=True)
    moa_started_at = models.DateTimeField(null=True, blank=True)
    moa_signed_at = models.DateTimeField(null=True, blank=True)
    implementation_started_at = models.DateTimeField(null=True, blank=True)
    implementation_completed_at = models.DateTimeField(null=True, blank=True)
    partial_reports_submitted_at = models.DateTimeField(null=True, blank=True)
    final_reports_submitted_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    participants_total = models.PositiveIntegerField(null=True, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    date_venue = models.TextField(blank=True, default="")
    extension_site = models.CharField(max_length=255, blank=True, default="")
    rationale = models.TextField(blank=True, default="")
    objectives_general = models.TextField(blank=True, default="")
    objectives_specific = models.TextField(blank=True, default="")
    methodology = models.TextField(blank=True, default="")
    output_outcome = models.TextField(blank=True, default="")
    monitoring_eval = models.TextField(blank=True, default="")
    gender_issues = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-last_saved_at"]

    def __str__(self):
        return self.display_title

    @property
    def display_title(self):
        return self.title or self.research_title or f"Proposal {self.pk}"

    @property
    def total_participants_profiled(self):
        """Participants counted at profiling time (see ``sex_total``)."""
        return self.sex_total

    def clean(self):
        if self.end_date and self.start_date and self.end_date < self.start_date:
            raise ValidationError("End date cannot be earlier than start date.")
        if self.current_step < 1:
            raise ValidationError("Current step must be at least 1.")

    def save(self, *args, **kwargs):
        self.sync_overall_status()
        self.sync_highest_progress()
        self.full_clean()
        super().save(*args, **kwargs)

    def get_current_review_round(self):
        return self.review_rounds.order_by("-round_no").first()

    def get_active_review_round(self):
        return self.review_rounds.filter(is_closed=False).order_by("-round_no").first()

    def start_review_round(self):
        ProposalReviewRound = apps.get_model("proposals", "ProposalReviewRound")

        active_round = self.get_active_review_round()
        if active_round:
            return active_round

        current = self.get_current_review_round()
        next_round_no = 1 if not current else current.round_no + 1

        return ProposalReviewRound.objects.create(
            proposal=self,
            round_no=next_round_no,
        )
    
    def resubmit(self):
        current_round = self.get_current_review_round()

        if current_round:
            current_round.is_closed = True
            current_round.ready_for_staff_summary = False
            current_round.save()

        self.is_locked = False
        self.start_review_round()
        self.transition_proposal_status(self.ProposalStatus.SUBMITTED_FOR_REVIEW)
        self.save()

    def resubmit_for_recheck(self):
        ProposalEvaluatorAssignment = apps.get_model(
            "proposals",
            "ProposalEvaluatorAssignment",
        )

        current_round = self.get_active_review_round()
        if not current_round:
            current_round = self.start_review_round()

        ProposalEvaluatorAssignment.objects.filter(
            proposal=self,
            review_round=current_round,
            is_active=True,
        ).update(is_completed=False)

        current_round.evaluator_review_done = False
        current_round.director_review_done = False
        current_round.ready_for_staff_summary = False
        current_round.save(
            update_fields=[
                "evaluator_review_done",
                "director_review_done",
                "ready_for_staff_summary",
            ]
        )

        self.transition_proposal_status(
            self.ProposalStatus.SUBMITTED_FOR_REVIEW
        )

    PROPOSAL_PROGRESS_MAP = {
        ProposalStatus.DRAFTING: 10,
        ProposalStatus.SUBMITTED_FOR_REVIEW: 25,
        ProposalStatus.IN_REVIEW: 40,
        ProposalStatus.REVIEW_SUMMARY_ISSUED: 50,
        ProposalStatus.FOR_REVISION: 55,
        ProposalStatus.READY_FOR_PRINTING: 70,
        ProposalStatus.FOR_SUBMISSION_AND_UPLOAD: 85,
        ProposalStatus.APPROVED: 95,
        ProposalStatus.COMPLETED: 100,
    }

    MOA_PROGRESS_MAP = {
        MOAStatus.NOT_REQUIRED: 100,
        MOAStatus.NOT_STARTED: 0,
        MOAStatus.DRAFT: 15,
        MOAStatus.LEGAL_REVIEW: 35,
        MOAStatus.FOR_REVISION: 50,
        MOAStatus.CERTIFICATION_READY: 70,
        MOAStatus.AGENDA_AND_PRESENTATION: 85,
        MOAStatus.COMPLETED: 100,
    }

    IMPLEMENTATION_PROGRESS_MAP = {
        ImplementationStatus.NOT_STARTED: 0,
        ImplementationStatus.PREPARATION: 0,  # legacy status, no longer shown in active flow
        ImplementationStatus.IMPLEMENTATION: 16,
        ImplementationStatus.POST_ACTIVITY_REPORT: 33,
        ImplementationStatus.TERMINAL_REPORT: 50,
        ImplementationStatus.MONITORING: 66,
        ImplementationStatus.REVISION: 83,
        ImplementationStatus.COMPLETED: 100,
    }

    # Ordered (status_code, transition_method_name, label, description) tuples that drive
    # the MOA Tracker / Implementation Tracker stepper UIs and the advance/regress actions.
    MOA_FLOW = [
        (MOAStatus.DRAFT, "mark_moa_draft", "Drafting",
         "Preparing the initial Memorandum of Agreement draft."),
        (MOAStatus.LEGAL_REVIEW, "mark_moa_legal_review", "Legal Review",
         "MOA draft is under review by the Legal Office."),
        (MOAStatus.FOR_REVISION, "mark_moa_for_revision", "Under Revision",
         "MOA returned to the proponent/legal team for revision."),
        (MOAStatus.CERTIFICATION_READY, "mark_moa_certification_ready", "Certification Ready",
         "MOA has been cleared and is ready for certification."),
        (MOAStatus.AGENDA_AND_PRESENTATION, "mark_moa_agenda_and_presentation", "Agenda Brief & Presentation",
         "MOA is included in the agenda for briefing/presentation to the approving body."),
        (MOAStatus.COMPLETED, "mark_moa_completed", "MOA Completed",
         "MOA has been signed by all parties and is complete."),
    ]

    IMPLEMENTATION_FLOW = [
        (ImplementationStatus.IMPLEMENTATION, "mark_implementation_ongoing",
         "Implementation of Extension Activity",
         "Proponent/s conduct the approved extension activities."),
        (ImplementationStatus.POST_ACTIVITY_REPORT, "mark_post_activity_report",
         "Post-Extension Activity Report Submission",
         "Proponent/s submit the post-activity report with documentation to the Extension Office."),
        (ImplementationStatus.TERMINAL_REPORT, "mark_terminal_report",
         "Extension Progress Report",
         "Proponent/s submit periodic progress reports for ongoing extension projects to the Extension Office."),
        (ImplementationStatus.MONITORING, "mark_implementation_monitoring",
         "Monitoring and Evaluation",
         "Proponent/s and the Extension Office conduct monitoring visits for implementation status and field validation."),
        (ImplementationStatus.REVISION, "mark_implementation_revision",
         "Summary of Comments and Actions Taken",
         "Proponent/s address evaluation findings and prepare the Summary of Comments and Actions Taken."),
        (ImplementationStatus.COMPLETED, "mark_implementation_completed",
         "Final Evaluation and Documentation",
         "Proponent/s and the Extension Office submit the terminal report and final documentation."),
    ]

    def _flow_index(self, flow, status_code):
        order = [code for code, *_ in flow]
        try:
            return order.index(status_code)
        except ValueError:
            return -1

    def _step_states(self, flow, status_code):
        idx = self._flow_index(flow, status_code)
        steps = []
        for i, (code, method_name, label, desc) in enumerate(flow):
            if idx == -1:
                state = "upcoming"
            elif i < idx:
                state = "completed"
            elif i == idx:
                state = "current"
            else:
                state = "upcoming"
            steps.append({
                "no": i + 1,
                "code": code,
                "label": label,
                "desc": desc,
                "state": state,
            })
        return steps

    def moa_step_states(self):
        """Ordered MOA steps annotated with completed/current/upcoming state, for the tracker UI."""
        return self._step_states(self.MOA_FLOW, self.moa_status)

    def implementation_step_states(self):
        """Ordered Implementation steps annotated with completed/current/upcoming state.

        The approved institutional process labels these as steps 7 through 12
        because Proposal and MOA processing happen before implementation.
        """
        steps = self._step_states(self.IMPLEMENTATION_FLOW, self.implementation_status)
        for idx, step in enumerate(steps, start=7):
            step["no"] = idx
        return steps

    def advance_moa(self):
        """Move moa_status to the next step in MOA_FLOW. Returns True if it advanced."""
        if self.moa_status in {self.MOAStatus.NOT_STARTED, self.MOAStatus.NOT_REQUIRED}:
            self.mark_moa_draft()
            return True

        idx = self._flow_index(self.MOA_FLOW, self.moa_status)
        if idx == -1 or idx + 1 >= len(self.MOA_FLOW):
            return False

        _, method_name, *_ = self.MOA_FLOW[idx + 1]
        getattr(self, method_name)()
        return True

    def regress_moa(self):
        """Move moa_status back to the previous step in MOA_FLOW. Returns True if it moved back."""
        idx = self._flow_index(self.MOA_FLOW, self.moa_status)
        if idx <= 0:
            return False

        _, method_name, *_ = self.MOA_FLOW[idx - 1]
        getattr(self, method_name)()
        return True

    def advance_implementation(self):
        """Move implementation_status to the next step in IMPLEMENTATION_FLOW."""
        if self.implementation_status in {
            self.ImplementationStatus.NOT_STARTED,
            self.ImplementationStatus.PREPARATION,  # legacy records
        }:
            self.mark_implementation_ongoing()
            return True

        idx = self._flow_index(self.IMPLEMENTATION_FLOW, self.implementation_status)
        if idx == -1 or idx + 1 >= len(self.IMPLEMENTATION_FLOW):
            return False

        _, method_name, *_ = self.IMPLEMENTATION_FLOW[idx + 1]
        getattr(self, method_name)()
        return True

    def regress_implementation(self):
        """Move implementation_status back to the previous step in IMPLEMENTATION_FLOW."""
        idx = self._flow_index(self.IMPLEMENTATION_FLOW, self.implementation_status)
        if idx <= 0:
            return False

        _, method_name, *_ = self.IMPLEMENTATION_FLOW[idx - 1]
        getattr(self, method_name)()
        return True

    @property
    def proposal_progress(self):
        return self.PROPOSAL_PROGRESS_MAP.get(self.proposal_status, 0)

    @property
    def moa_progress(self):
        return self.MOA_PROGRESS_MAP.get(self.moa_status, 0)

    @property
    def implementation_progress(self):
        return self.IMPLEMENTATION_PROGRESS_MAP.get(self.implementation_status, 0)

    def phase_shares(self):
        """Shares of overall progress as (proposal, MOA, implementation) fractions.

        Reads the admin-editable ``WorkflowPhase`` weights - the same numbers
        drawn as rings on the public Services page - so the published split and
        this calculation can never disagree. The three always sum to 1.0.
        """
        # Imported lazily: details is a sibling app and this property is also
        # exercised during migrations, when the app registry is partly built.
        from details.models import WorkflowPhase

        shares = WorkflowPhase.phase_shares(include_moa=bool(self.requires_moa))
        return (
            shares[WorkflowPhase.Key.PROPOSAL],
            shares[WorkflowPhase.Key.MOA],
            shares[WorkflowPhase.Key.IMPLEMENTATION],
        )

    @property
    def overall_progress(self):
        if self.status == self.OverallStatus.COMPLETED:
            return 100
        if self.status in {self.OverallStatus.REJECTED, self.OverallStatus.CANCELLED}:
            return 0

        proposal_share, moa_share, implementation_share = self.phase_shares()
        weighted = (
            (self.proposal_progress * proposal_share)
            + (self.moa_progress * moa_share)
            + (self.implementation_progress * implementation_share)
        )
        return min(100, max(0, _round_half_up(weighted)))

    @property
    def current_phase_label(self):
        if self.status == self.OverallStatus.COMPLETED:
            return "Extension Finished"
        if self.implementation_status != self.ImplementationStatus.NOT_STARTED:
            return "Implementation"
        # A completed proposal awaiting its MOA belongs in the MOA queue,
        # even before drafting starts. Keep its actual MOA progress at zero.
        if self.requires_moa and (
            self.moa_status not in {self.MOAStatus.NOT_STARTED, self.MOAStatus.NOT_REQUIRED}
            or (
                self.proposal_status == self.ProposalStatus.COMPLETED
                and self.moa_status == self.MOAStatus.NOT_STARTED
            )
        ):
            return "MOA"
        return "Proposal"

    @property
    def current_status_label(self):
        if self.status == self.OverallStatus.COMPLETED:
            return "Extension Finished"
        if self.current_phase_label == "Implementation":
            return self.get_implementation_status_display()
        if self.current_phase_label == "MOA":
            return self.get_moa_status_display()
        return self.get_proposal_status_display()

    def sync_highest_progress(self):
        self.highest_proposal_progress = max(
            self.highest_proposal_progress or 0,
            self.proposal_progress,
        )
        self.highest_moa_progress = max(
            self.highest_moa_progress or 0,
            self.moa_progress,
        )
        self.highest_implementation_progress = max(
            self.highest_implementation_progress or 0,
            self.implementation_progress,
        )

    def sync_overall_status(self):
        if self.status in {self.OverallStatus.REJECTED, self.OverallStatus.CANCELLED}:
            return

        if (
            self.proposal_status == self.ProposalStatus.COMPLETED
            and (
                not self.requires_moa
                or self.moa_status in {self.MOAStatus.NOT_REQUIRED, self.MOAStatus.COMPLETED}
            )
            and self.implementation_status == self.ImplementationStatus.COMPLETED
        ):
            self.status = self.OverallStatus.COMPLETED
            if not self.closed_at:
                self.closed_at = timezone.now()
            return

        if (
            self.proposal_status != self.ProposalStatus.DRAFTING
            or self.moa_status != self.MOAStatus.NOT_STARTED
            or self.implementation_status != self.ImplementationStatus.NOT_STARTED
        ):
            self.status = self.OverallStatus.ACTIVE
        else:
            self.status = self.OverallStatus.DRAFT

    def lock_and_submit(self):
        self.proposal_status = self.ProposalStatus.SUBMITTED_FOR_REVIEW
        self.review_level = self.ReviewLevel.DEPARTMENT
        self.is_locked = True
        if not self.submitted_at:
            self.submitted_at = timezone.now()
        self.save(
            update_fields=[
                "proposal_status",
                "review_level",
                "is_locked",
                "submitted_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_in_review(self, review_level=""):
        self.proposal_status = self.ProposalStatus.IN_REVIEW
        if review_level in {
            self.ReviewLevel.DEPARTMENT,
            self.ReviewLevel.CAMPUS,
            self.ReviewLevel.DIRECTOR,
        }:
            self.review_level = review_level
        self.save(
            update_fields=[
                "proposal_status",
                "review_level",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def transition_proposal_status(self, new_status):
        """
        Strict workflow control for proposal-phase statuses.

        Lifecycle:
            DRAFTING -> SUBMITTED_FOR_REVIEW -> IN_REVIEW -> (FOR_REVISION -> SUBMITTED_FOR_REVIEW)*
            IN_REVIEW -> READY_FOR_PRINTING
            READY_FOR_PRINTING -> FOR_SUBMISSION_AND_UPLOAD
            FOR_SUBMISSION_AND_UPLOAD -> APPROVED
            APPROVED -> COMPLETED
        """

        allowed = {
            self.ProposalStatus.SUBMITTED_FOR_REVIEW: [
                self.ProposalStatus.IN_REVIEW,
            ],
            self.ProposalStatus.IN_REVIEW: [
                self.ProposalStatus.FOR_REVISION,
                self.ProposalStatus.READY_FOR_PRINTING,  # director clears for printing
            ],
            self.ProposalStatus.FOR_REVISION: [
                self.ProposalStatus.SUBMITTED_FOR_REVIEW,  # resubmission creates new round
            ],
            self.ProposalStatus.READY_FOR_PRINTING: [
                self.ProposalStatus.FOR_SUBMISSION_AND_UPLOAD,  # proponent downloads/prints
            ],
            self.ProposalStatus.FOR_SUBMISSION_AND_UPLOAD: [
                self.ProposalStatus.APPROVED,  # proponent uploads signed proposal
            ],
            self.ProposalStatus.APPROVED: [
                self.ProposalStatus.COMPLETED,  # staff releases final documents
            ],
        }

        current = self.proposal_status

        if new_status not in allowed.get(current, []):
            raise ValidationError(f"Invalid transition: {current} → {new_status}")

        self.proposal_status = new_status

        # Lock behavior
        if new_status in {
            self.ProposalStatus.SUBMITTED_FOR_REVIEW,
            self.ProposalStatus.READY_FOR_PRINTING,
            self.ProposalStatus.FOR_SUBMISSION_AND_UPLOAD,
            self.ProposalStatus.APPROVED,
            self.ProposalStatus.COMPLETED,
        }:
            self.is_locked = True
        elif new_status == self.ProposalStatus.FOR_REVISION:
            self.is_locked = False

        # Review level is only meaningful during review
        if new_status in {
            self.ProposalStatus.READY_FOR_PRINTING,
            self.ProposalStatus.FOR_SUBMISSION_AND_UPLOAD,
            self.ProposalStatus.APPROVED,
            self.ProposalStatus.COMPLETED,
        }:
            self.review_level = ""

        if new_status == self.ProposalStatus.APPROVED and not self.approved_at:
            self.approved_at = timezone.now()

        self.save(update_fields=["proposal_status", "is_locked", "review_level", "approved_at"])

    def return_for_revision(self):
        self.proposal_status = self.ProposalStatus.FOR_REVISION
        self.is_locked = False
        self.save(
            update_fields=[
                "proposal_status",
                "is_locked",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_ready_for_printing(self):
        # Director has cleared the proposal for printing (not final approval yet).
        self.proposal_status = self.ProposalStatus.READY_FOR_PRINTING
        self.review_level = ""
        self.is_locked = True
        self.save(
            update_fields=[
                "proposal_status",
                "review_level",
                "is_locked",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_for_submission_and_upload(self):
        # Proponent has printed/downloaded the proposal and should now upload signed copies.
        self.proposal_status = self.ProposalStatus.FOR_SUBMISSION_AND_UPLOAD
        self.review_level = ""
        self.is_locked = True
        self.save(
            update_fields=[
                "proposal_status",
                "review_level",
                "is_locked",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def approve_proposal(self):
        self.proposal_status = self.ProposalStatus.APPROVED
        self.review_level = ""
        self.is_locked = True
        if not self.approved_at:
            self.approved_at = timezone.now()
        self.save(
            update_fields=[
                "proposal_status",
                "review_level",
                "is_locked",
                "approved_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_proposal_completed(self):
        # Proposal phase completed: staff has released LOA, Endorsement, and Extension Agreement.
        self.proposal_status = self.ProposalStatus.COMPLETED
        self.is_locked = True
        self.save(
            update_fields=[
                "proposal_status",
                "is_locked",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_rejected(self):
        self.status = self.OverallStatus.REJECTED
        self.review_level = ""
        self.save(update_fields=["status", "review_level", "last_saved_at"])

    def mark_cancelled(self):
        self.status = self.OverallStatus.CANCELLED
        self.save(update_fields=["status", "last_saved_at"])

    def mark_moa_not_required(self):
        self.requires_moa = False
        self.moa_status = self.MOAStatus.NOT_REQUIRED
        self.save(
            update_fields=[
                "requires_moa",
                "moa_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_draft(self):
        self.requires_moa = True
        self.moa_status = self.MOAStatus.DRAFT
        if not self.moa_started_at:
            self.moa_started_at = timezone.now()
        self.save(
            update_fields=[
                "requires_moa",
                "moa_status",
                "moa_started_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_legal_review(self):
        self.moa_status = self.MOAStatus.LEGAL_REVIEW
        self.save(
            update_fields=[
                "moa_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_for_revision(self):
        self.moa_status = self.MOAStatus.FOR_REVISION
        self.save(
            update_fields=[
                "moa_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_certification_ready(self):
        self.moa_status = self.MOAStatus.CERTIFICATION_READY
        self.save(
            update_fields=[
                "moa_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_agenda_and_presentation(self):
        self.moa_status = self.MOAStatus.AGENDA_AND_PRESENTATION
        self.save(
            update_fields=[
                "moa_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_moa_completed(self):
        self.moa_status = self.MOAStatus.COMPLETED
        if not self.moa_signed_at:
            self.moa_signed_at = timezone.now()
        self.save(
            update_fields=[
                "moa_status",
                "moa_signed_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_implementation_preparation(self):
        self.implementation_status = self.ImplementationStatus.PREPARATION
        if not self.implementation_started_at:
            self.implementation_started_at = timezone.now()
        self.save(
            update_fields=[
                "implementation_status",
                "implementation_started_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_implementation_ongoing(self):
        self.implementation_status = self.ImplementationStatus.IMPLEMENTATION
        self.save(
            update_fields=[
                "implementation_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_implementation_monitoring(self):
        self.implementation_status = self.ImplementationStatus.MONITORING
        self.save(
            update_fields=[
                "implementation_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_post_activity_report(self):
        self.implementation_status = self.ImplementationStatus.POST_ACTIVITY_REPORT
        if not self.partial_reports_submitted_at:
            self.partial_reports_submitted_at = timezone.now()
        self.save(
            update_fields=[
                "implementation_status",
                "partial_reports_submitted_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_terminal_report(self):
        self.implementation_status = self.ImplementationStatus.TERMINAL_REPORT
        if not self.final_reports_submitted_at:
            self.final_reports_submitted_at = timezone.now()
        self.save(
            update_fields=[
                "implementation_status",
                "final_reports_submitted_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_implementation_revision(self):
        self.implementation_status = self.ImplementationStatus.REVISION
        self.save(
            update_fields=[
                "implementation_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_implementation_completed(self):
        self.implementation_status = self.ImplementationStatus.COMPLETED
        if not self.implementation_completed_at:
            self.implementation_completed_at = timezone.now()
        if not self.final_reports_submitted_at:
            self.final_reports_submitted_at = timezone.now()
        self.save(
            update_fields=[
                "implementation_status",
                "implementation_completed_at",
                "final_reports_submitted_at",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

    def mark_closed(self):
        self.proposal_status = self.ProposalStatus.COMPLETED
        if self.requires_moa and self.moa_status == self.MOAStatus.NOT_STARTED:
            self.moa_status = self.MOAStatus.COMPLETED
        if self.implementation_status != self.ImplementationStatus.COMPLETED:
            self.implementation_status = self.ImplementationStatus.COMPLETED
        self.status = self.OverallStatus.COMPLETED
        if not self.closed_at:
            self.closed_at = timezone.now()
        self.save(
            update_fields=[
                "proposal_status",
                "moa_status",
                "implementation_status",
                "status",
                "closed_at",
                "highest_proposal_progress",
                "highest_moa_progress",
                "highest_implementation_progress",
                "last_saved_at",
            ]
        )

import os

def moa_upload_path(instance, filename):
    return os.path.join("moa", str(instance.proposal.id), filename)


class MOASubmission(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    proposal = models.OneToOneField(
        "Proposal",
        on_delete=models.CASCADE,
        related_name="moa_submission",
    )
    partner_agency_name = models.CharField(max_length=255, verbose_name="Name of Partner Agency")
    partner_address = models.TextField(verbose_name="Address of Partner Agency")
    year = models.PositiveSmallIntegerField(verbose_name="Year")
    duration = models.PositiveSmallIntegerField(verbose_name="Duration (years)", default=3)
    moa_file = models.FileField(upload_to=moa_upload_path, verbose_name="MOA Draft File")

    submitted_by = models.ForeignKey(
        "auth.User",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="moa_submissions",
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "MOA Submission"

    def __str__(self):
        return f"MOA for {self.partner_agency_name} ({self.year})"

class MOANotification(models.Model):

    class NotificationType(models.TextChoices):
        REVISION     = "revision",            "Sent for Revision"
        CERT_READY   = "certification_ready", "Certification Ready"
        LEGAL_REVIEW = "legal_review",        "In Legal Review"
        AGENDA       = "agenda",              "Agenda Brief & Presentation"
        COMPLETED    = "completed",           "MOA Completed"
        GENERAL      = "general",             "General"

    proposal  = models.ForeignKey(
        "Proposal", on_delete=models.CASCADE, related_name="moa_notifications",
    )
    recipient = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE, related_name="moa_inbox",
    )
    sent_by   = models.ForeignKey(
        "auth.User", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="moa_sent_notifications",
    )
    notification_type = models.CharField(
        max_length=30, choices=NotificationType.choices,
        default=NotificationType.GENERAL,
    )
    message    = models.TextField()
    is_read    = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "MOA Notification"

    def __str__(self):
        return f"[{self.notification_type}] → {self.recipient} | {self.proposal}"

class ProposalCollaborator(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="collaborators",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="proposal_collaborations",
    )
    can_edit = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "user"],
                name="unique_proposal_collaborator",
            )
        ]

    def __str__(self):
        return f"{self.user} -> {self.proposal}"


class ProposalProponent(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="proponents",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="proposal_proponentships",
    )
    full_name = models.CharField(max_length=200)
    designation = models.CharField(max_length=200, blank=True, default="")
    specialization = models.CharField(max_length=200, blank=True, default="")
    role = models.CharField(max_length=120, blank=True, default="")
    cp_number = models.CharField(max_length=50, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    #: Manual position in the proponent list. The admin can reorder rows on the
    #: wizard step, and the generated documents print proponents in this order.
    sort_order = models.PositiveIntegerField(default=0)
    #: Values of admin-built repeater fields that are not mapped onto one of the
    #: columns above, keyed by ``DynamicFormField.field_key``.
    extra_fields = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "user"],
                condition=Q(user__isnull=False),
                name="unique_proposal_proponent_user_nonnull",
            )
        ]

    def __str__(self):
        return self.full_name


class SDG(models.Model):
    code = models.CharField(max_length=30, unique=True)
    title = models.CharField(max_length=255)

    def __str__(self):
        return f"{self.code}: {self.title}"


class ExtensionThrust(models.Model):
    name = models.CharField(max_length=255, unique=True)

    def __str__(self):
        return self.name


class ParticipantsProfiling(SexDisaggregatedMixin, models.Model):
    proposal = models.OneToOneField(
        Proposal,
        on_delete=models.CASCADE,
        related_name="profiling",
    )
    sex_male = models.PositiveIntegerField(null=True, blank=True)
    sex_female = models.PositiveIntegerField(null=True, blank=True)

    def __str__(self):
        return f"Profiling for {self.proposal}"


class ProposalImpact(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="impacts",
    )
    campus = models.CharField(max_length=120)
    year = models.PositiveIntegerField()
    metric = models.CharField(max_length=50)
    value = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.proposal} - {self.metric} ({self.year})"


class ProgramProject(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="program_projects",
    )
    title = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0)
    leader_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="led_program_projects",
    )

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.title


class ProposalSDG(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="sdg_links",
    )
    sdg_code = models.CharField(max_length=30, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "sdg_code"],
                name="unique_proposal_sdg",
            )
        ]

    def __str__(self):
        return f"{self.proposal} - SDG {self.sdg_code}"


class ProposalThrust(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="thrust_links",
    )
    thrust_name = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "thrust_name"],
                name="unique_proposal_thrust",
            )
        ]

    def __str__(self):
        return f"{self.proposal} - {self.thrust_name}"


class ProposalGenderIssue(models.Model):
    """One gender issue / mandate the proponent typed on step 10.

    The step is a free-text repeater (same shape as the Methodology step), so
    ``issue_label`` holds exactly what was typed and rows are kept in entry
    order.  ``issue_key`` is only filled when the typed text matches one of the
    canonical mandates in ``GENDER_ISSUE_LIST``; the DOCX templates still list
    those four as fixed rows, and the key is what ticks them off.
    """

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="gender_issue_links",
    )
    issue_key = models.CharField(max_length=100, blank=True, default="")
    issue_label = models.TextField()

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.issue_label[:50]


class ProposalEditorPresence(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="editor_presences",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="proposal_editor_presences",
    )
    step = models.PositiveIntegerField(default=1)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "user"],
                name="unique_proposal_editor_presence",
            )
        ]

    def __str__(self):
        return f"{self.user} editing Proposal {self.proposal_id}"

    @property
    def is_active(self):
        return self.last_seen >= timezone.now() - timedelta(seconds=45)


class ProposalSpecificObjective(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="specific_objectives",
    )
    program_project = models.ForeignKey(
        ProgramProject,
        on_delete=models.CASCADE,
        related_name="specific_objectives",
        blank=True,
        null=True,
    )
    objective = models.TextField()

    def __str__(self):
        if self.program_project:
            return f"{self.program_project.title}: {self.objective[:50]}"
        return self.objective[:50]


class ProposalMethodology(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="methodologies",
    )
    item = models.TextField()

    def __str__(self):
        return self.item[:50]


class ProposalOutputOutcome(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="output_outcomes",
    )
    item = models.TextField()

    def __str__(self):
        return self.item[:50]


class ProposalAttachment(models.Model):
    class Category(models.TextChoices):
        DETAILS_OF_ACTIVITIES = "details_of_activities", "Details of Activities"
        MONITORING_EVAL = "monitoring_eval", "Monitoring and Evaluation"
        ABSTRACT = "abstract", "Research Abstract"
        CERT_COMPLETION = "cert_completion", "Certificate of Completion"
        OTHER = "other", "Other"

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file = models.FileField(upload_to="proposal_files/attachments/")
    label = models.CharField(max_length=255, blank=True, default="")
    category = models.CharField(
        max_length=50,
        choices=Category.choices,
        default=Category.DETAILS_OF_ACTIVITIES,
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.label or self.file.name


class ProposalReviewRound(models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="review_rounds",
    )
    round_no = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    is_closed = models.BooleanField(default=False)

    department_review_done = models.BooleanField(default=False)
    campus_review_done = models.BooleanField(default=False)
    director_review_done = models.BooleanField(default=False)

    evaluator_review_required = models.BooleanField(default=False)
    evaluator_review_done = models.BooleanField(default=False)

    ready_for_staff_summary = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "round_no"],
                name="unique_proposal_review_round",
            )
        ]
        ordering = ["round_no"]

    def __str__(self):
        return f"{self.proposal} - Review Round {self.round_no}"

    def clean(self):
        if self.ready_for_staff_summary and not self.director_review_done:
            raise ValidationError(
                "Director review must be completed before marking ready for staff summary."
            )

        if self.evaluator_review_done and not self.evaluator_review_required:
            raise ValidationError(
                "Evaluator review cannot be marked done if evaluator review is not required."
            )

        if (
            self.ready_for_staff_summary
            and self.evaluator_review_required
            and not self.evaluator_review_done
        ):
            raise ValidationError(
                "Evaluator review must be completed before marking ready for staff summary."
            )

        if self.is_closed and not self.ready_for_staff_summary:
            raise ValidationError(
                "A review round should not be closed before it is ready for staff summary."
            )

    def refresh_evaluator_review_done(self):
        active_assignments = self.evaluator_assignments.filter(is_active=True)

        if not self.evaluator_review_required:
            self.evaluator_review_done = False
        elif not active_assignments.exists():
            self.evaluator_review_done = False
        else:
            self.evaluator_review_done = not active_assignments.filter(
                is_completed=False
            ).exists()

        self.save(update_fields=["evaluator_review_done"])

    def can_be_marked_ready_for_summary(self):
        if not self.director_review_done:
            return False
        if self.evaluator_review_required and not self.evaluator_review_done:
            return False
        return True

    def mark_ready_for_staff_summary(self):
        if not self.director_review_done:
            raise ValidationError("Director review must be completed.")
        self.ready_for_staff_summary = True
        self.save(update_fields=["ready_for_staff_summary"])


class ReviewRoundScopedModel(models.Model):
    """A row that must point at a review round of its own proposal."""

    class Meta:
        abstract = True


class ProposalSectionComment(ReviewRoundScopedModel, models.Model):
    class ReviewerRole(models.TextChoices):
        DEPARTMENT_COORDINATOR = "DEPARTMENT_COORDINATOR", "Department Coordinator"
        CAMPUS_COORDINATOR = "CAMPUS_COORDINATOR", "Campus Coordinator"
        DIRECTOR = "DIRECTOR", "Director"
        EVALUATOR = "EVALUATOR", "Evaluator"

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="section_comments",
    )
    review_round = models.ForeignKey(
        ProposalReviewRound,
        on_delete=models.CASCADE,
        related_name="comments",
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="proposal_section_comments",
    )
    reviewer_role = models.CharField(max_length=50, choices=ReviewerRole.choices)
    step_no = models.PositiveIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(20)]
    )
    comment = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    is_resolved = models.BooleanField(default=False)
    is_visible_to_proponent = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "review_round", "reviewer", "step_no"],
                name="unique_section_comment_per_reviewer_step_round",
            )
        ]
        ordering = ["step_no", "created_at"]

    def __str__(self):
        return f"{self.proposal} - Round {self.review_round.round_no} - Step {self.step_no}"


class ProposalEvaluatorAssignment(ReviewRoundScopedModel, models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="evaluator_assignments",
    )
    review_round = models.ForeignKey(
        ProposalReviewRound,
        on_delete=models.CASCADE,
        related_name="evaluator_assignments",
    )
    evaluator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="proposal_evaluator_assignments",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assigned_evaluators",
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)
    is_completed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "review_round", "evaluator"],
                name="unique_evaluator_assignment_per_round",
            )
        ]
        ordering = ["-assigned_at"]

    def clean(self):
        super().clean()

        assigner_profile = getattr(self.assigned_by, "profile", None)
        if not assigner_profile or assigner_profile.role != "DIRECTOR":
            raise ValidationError("Only a Director can assign evaluators.")

        evaluator_profile = getattr(self.evaluator, "profile", None)
        allowed_roles = {"FACULTY", "EVALUATOR", "DEPARTMENT_COORDINATOR", "CAMPUS_COORDINATOR"}
        if not evaluator_profile or evaluator_profile.role not in allowed_roles:
            raise ValidationError("Selected user is not eligible to be assigned as evaluator.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.proposal} - {self.evaluator} - Round {self.review_round.round_no}"


class ProposalCommentSummary(ReviewRoundScopedModel, models.Model):
    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="comment_summaries",
    )
    review_round = models.ForeignKey(
        ProposalReviewRound,
        on_delete=models.CASCADE,
        related_name="summaries",
    )
    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="proposal_comment_summaries",
    )
    summary_text = models.TextField()
    sent_to_proponent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "review_round"],
                name="unique_comment_summary_per_round",
            )
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.proposal} - Summary Round {self.review_round.round_no}"


class ProposalFinalDocument(models.Model):
    class DocumentType(models.TextChoices):
        SIGNED_PROPOSAL = "SIGNED_PROPOSAL", "Signed Proposal"
        EXTENSION_AGREEMENT = "EXTENSION_AGREEMENT", "Extension Agreement"
        ENDORSEMENT_FOR_APPROVAL = "ENDORSEMENT_FOR_APPROVAL", "Endorsement for Approval"
        LETTER_OF_AWARD = "LETTER_OF_AWARD", "Letter of Award"
        MOA = "MOA", "Memorandum of Agreement"
        REPORT_PARTIAL = "REPORT_PARTIAL", "Partial Report"
        REPORT_FINAL = "REPORT_FINAL", "Final Report"
        OTHER = "OTHER", "Other"

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="final_documents",
    )
    document_type = models.CharField(max_length=50, choices=DocumentType.choices)
    file = models.FileField(upload_to="proposal_final_documents/")
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_proposal_final_documents",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    remarks = models.TextField(blank=True, default="")
    is_verified = models.BooleanField(default=False)

    # Versioning: every upload/generation creates a NEW row instead of
    # overwriting the previous one, so the full history is preserved.
    # Exactly one row per (proposal, document_type) has is_current=True —
    # that's the version shown everywhere the "current" document is needed
    # (trackers, storage, downloads). Older rows stay around for the
    # version history.
    version = models.PositiveIntegerField(default=1)
    is_current = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["proposal", "document_type"],
                condition=Q(is_current=True),
                name="unique_current_final_document_per_type",
            )
        ]
        ordering = ["-version", "-uploaded_at"]

    def __str__(self):
        return f"{self.proposal} - {self.get_document_type_display()} (v{self.version})"

    @classmethod
    def add_version(cls, *, proposal, document_type, file, uploaded_by=None, remarks="", is_verified=False):
        """
        Create a new version of a proposal's document of the given type.
        Marks any previous version(s) as no longer current and assigns the
        next version number, so the document's full history is kept
        instead of being overwritten in place.
        """
        with transaction.atomic():
            existing = cls.objects.select_for_update().filter(
                proposal=proposal,
                document_type=document_type,
            )
            last = existing.order_by("-version").first()
            next_version = (last.version + 1) if last else 1
            existing.filter(is_current=True).update(is_current=False)

            return cls.objects.create(
                proposal=proposal,
                document_type=document_type,
                file=file,
                uploaded_by=uploaded_by,
                remarks=remarks,
                is_verified=is_verified,
                version=next_version,
                is_current=True,
            )
    
def documentation_photo_path(instance, filename):
    """Storage path for one terminal-report photo.

    Files are grouped per proposal and renamed to a random id, so two phones
    uploading ``IMG_0001.jpg`` in the same batch cannot overwrite each other
    and a replacement never inherits the old image's cached URL.
    """
    suffix = os.path.splitext(filename or "")[1].lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        suffix = ".jpg"
    return f"documentation_photos/{instance.proposal_id}/{uuid.uuid4().hex}{suffix}"


class DocumentationPhoto(models.Model):
    """One photo documenting an extension activity, with its caption.

    The terminal report the proponent files at "Final Evaluation and
    Documentation" requires *photo documentation in action with caption*
    (appendix E.13), so the proponent uploads these with the report and the
    public Gallery shows them — the office never has to collect the same
    pictures again.

    Legacy activities have no terminal report in the system, so the office
    attaches their documentation photos while importing the legacy proposal.
    Either way there is exactly one place photos live, keyed to the activity
    they document.

    ``is_visible`` lets the Extension Office keep a photo on the record while
    withholding it from the public gallery (a photo showing identifiable
    beneficiaries, for example), without deleting the documentation.
    """

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="documentation_photos",
    )
    image = models.ImageField(
        upload_to=documentation_photo_path,
        help_text="Photo of the activity, as submitted with the terminal report.",
    )
    caption = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text=(
            "What the photo shows, e.g. “Participants practising compost "
            "preparation.” Required by the terminal report (appendix E.13)."
        ),
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_documentation_photos",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    is_visible = models.BooleanField(
        default=True,
        help_text="Uncheck to keep the photo on file but out of the public gallery.",
    )
    order = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "Documentation Photo"

    def __str__(self):
        return self.caption or f"{self.proposal} · photo {self.pk}"

    def save(self, *args, **kwargs):
        if self.order is None or self.order == 0:
            last = (
                DocumentationPhoto.objects.filter(proposal_id=self.proposal_id)
                .aggregate(models.Max("order"))["order__max"]
                or 0
            )
            self.order = last + 1
        super().save(*args, **kwargs)

    @property
    def display_title(self):
        return self.caption or (self.proposal.display_title if self.proposal_id else "")


class ProposalPhaseLog(models.Model):
    """
    Audit trail entry for a MOA or Implementation stage transition.
    Created whenever a proposal's moa_status or implementation_status changes
    through the MOA Tracker / Implementation Tracker.
    """

    class Phase(models.TextChoices):
        MOA = "MOA", "MOA"
        IMPLEMENTATION = "IMPLEMENTATION", "Implementation"

    proposal = models.ForeignKey(
        Proposal,
        on_delete=models.CASCADE,
        related_name="phase_logs",
    )
    phase = models.CharField(max_length=20, choices=Phase.choices)
    from_status = models.CharField(max_length=40, blank=True, default="")
    to_status = models.CharField(max_length=40)
    remarks = models.TextField(blank=True, default="")
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposal_phase_logs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.proposal} - {self.get_phase_display()} - {self.to_status}"

    @property
    def from_status_label(self):
        if self.phase == self.Phase.MOA:
            return dict(Proposal.MOAStatus.choices).get(self.from_status, self.from_status)
        return dict(Proposal.ImplementationStatus.choices).get(self.from_status, self.from_status)

    @property
    def to_status_label(self):
        if self.phase == self.Phase.MOA:
            return dict(Proposal.MOAStatus.choices).get(self.to_status, self.to_status)
        return dict(Proposal.ImplementationStatus.choices).get(self.to_status, self.to_status)


@property
def has_draft_summary(self):
    return ProposalCommentSummary.objects.filter(
        proposal=self,
        sent_to_proponent=False
    ).exists()


@property
def summary_sent(self):
    return ProposalCommentSummary.objects.filter(
        proposal=self,
        sent_to_proponent=True
    ).exists()

def _template_key_choices():
    """Choices for ``ProposalTemplateOverride.key``.

    Imported lazily so ``template_store`` (which imports this model inside
    its functions) never participates in a module-level import cycle.
    """
    from .template_store import TEMPLATE_KEY_CHOICES

    return TEMPLATE_KEY_CHOICES


class ProposalTemplateOverride(models.Model):
    """Admin-uploaded replacement for one bundled document template.

    The proposal flow generates its downloadable documents (Form 1 DOCX,
    Training Design, clearance summary, work plan / Gantt chart / line-item
    budget spreadsheets) from templates that ship under
    ``proposals/template_files/``. Each row here replaces exactly one of
    those files — selected by ``key``, the bundled filename — so the office
    can refresh the official templates from the admin screens without a code
    deploy. ``proposals.template_store`` resolves which copy is live and
    falls back to the bundled file when no override exists.
    """

    key = models.CharField(
        max_length=80,
        unique=True,
        choices=_template_key_choices(),
        help_text="Which built-in template this file replaces.",
    )
    file = models.FileField(upload_to="proposal_templates/")
    notes = models.TextField(
        blank=True,
        default="",
        help_text="Optional note, e.g. what changed in this revision.",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]
        verbose_name = "Proposal template"
        verbose_name_plural = "Proposal templates"

    def __str__(self):
        from .template_store import TEMPLATE_FILES

        label = TEMPLATE_FILES.get(self.key, (self.key, ""))[0]
        return f"{label} ({self.key})"

    def clean(self):
        from django.core.exceptions import ValidationError

        from .template_store import is_valid_replacement

        super().clean()
        if self.key and self.file:
            filename = getattr(self.file, "name", "") or ""
            if not is_valid_replacement(self.key, filename):
                raise ValidationError(
                    {
                        "file": (
                            f"This template slot expects a .{self.key.rsplit('.', 1)[-1]} file "
                            f"matching '{self.key}'."
                        )
                    }
                )


class CustomProposalTemplate(models.Model):
    """A template file an administrator added to the system.

    ``ProposalTemplateOverride`` replaces a file the code already generates
    documents from. This model is the other direction: when the office's
    process changes and a new form or format is needed, the file can be
    stored here first — uploaded, edited, downloaded and removed from the
    "Proposal Document Templates" screen — before any generator reads it.

    ``key`` is a slug of the title plus the file's extension and is the
    stable identity later code should ask for, exactly like a bundled slot
    key. It never collides with one, which keeps the two namespaces apart.
    """

    title = models.CharField(max_length=180)
    key = models.CharField(
        max_length=120,
        unique=True,
        help_text="Stable identifier for this file, e.g. moa-renewal-form.docx.",
    )
    file = models.FileField(upload_to="proposal_templates/custom/")
    notes = models.TextField(
        blank=True,
        default="",
        help_text="What this file is for, or what changed in this revision.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Inactive files stay stored but are marked as not in use.",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]
        verbose_name = "Custom proposal template"
        verbose_name_plural = "Custom proposal templates"

    def __str__(self):
        return f"{self.title} ({self.key})"

    @property
    def extension(self):
        from .template_store import file_extension

        return file_extension(getattr(self.file, "name", "") or "")

    @property
    def filename(self):
        from pathlib import Path

        name = getattr(self.file, "name", "") or ""
        return Path(name).name if name else ""

    def clean(self):
        from django.core.exceptions import ValidationError

        from .template_store import TEMPLATE_FILES, custom_file_problem

        super().clean()

        if self.key in TEMPLATE_FILES:
            raise ValidationError(
                {
                    "key": (
                        f"'{self.key}' is a built-in template slot. Replace it on the "
                        "Proposal Document Templates screen instead of adding it again."
                    )
                }
            )

        filename = getattr(self.file, "name", "") or ""
        if filename:
            problem = custom_file_problem(filename)
            if problem:
                raise ValidationError({"file": problem})
