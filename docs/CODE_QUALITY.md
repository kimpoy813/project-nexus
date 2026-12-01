# Code quality: the AI-SLOP gate

This project uses [**ai-slop-detector**](https://github.com/flamehaven01/ai-slop-detector)
(`ai-slop-detector` on PyPI) to measure how much of the code is real
implementation rather than filler, and to catch structural problems a test suite
cannot see: stubs left behind, copy-pasted functions, functions nobody can hold
in their head, and exceptions swallowed without a trace.

It is a static analyser: it reads the source, not the running app, and it never
edits anything unless you pass `--fix`.

---

## Running it

```bash
pip install -r requirements.txt -r requirements-quality.txt

python scripts/quality_gate.py --report   # the CI gate, with a summary
slop-detector --project .                 # full report in the terminal
slop-detector --project --gate .          # PASS / HALT with the raw metrics
slop-detector review .                    # only the code changed since HEAD
slop-detector --project --format ai-md .  # a Markdown work order for an agent
```

`scripts/quality_gate.py` compares the run against `quality-baseline.json`:

| Rule | Effect |
| --- | --- |
| no `runtime_unavailable_dependency` findings | the analysis must see the project's dependencies, or no score is reported |
| weighted deficit score ≤ baseline + 1.5 | stops slow decay between commits |
| weighted deficit score ≤ 30 | hard ceiling, even without a baseline |
| no `critical` findings | a critical finding fails the gate outright |

When you improve the code on purpose, record the new score:

```bash
python scripts/quality_gate.py --update
```

CI runs the same script in the `quality` job of
`.github/workflows/checks.yml`.

---

## Configuration

`.slopconfig.yaml` is deliberately small:

- **`ignore`** — generated or third-party trees (`frontend/node_modules`,
  `static/vendor`, `public`, `staticfiles`, `**/migrations/**`) and Django
  `tests_*.py` / `accounts/tests/**`. Migrations are generated files; tests
  legitimately repeat `setUp` bodies.
- **Nothing is disabled.** The first scan reported 557
  `runtime_unavailable_dependency` findings because the analyser's own runtime
  had no Django installed: it can only tell a declared import from a phantom one
  when the packages are importable. Installing `requirements.txt` first removes
  all of them, which is what CI does. `patterns.disabled` cannot cover this —
  it only accepts registered pattern ids — so `scripts/quality_gate.py` fails
  with an install hint whenever those findings appear, instead of reporting a
  meaningless score.
- **`god_function`** thresholds raised to complexity 20 / 120 lines and
  **`nested_complexity`** to depth 5 / complexity 40: a Django view that
  authorises a request, validates a form and branches on workflow state is long
  by nature. The thresholds still flag the functions that genuinely need
  splitting.
- **`phantom_import_allowlist`** — `botocore.exceptions` and
  `storages.backends.s3` are optional (only S3 deployments install them) and are
  imported lazily.

Everything else is measured as-is, including `# noqa` / `# type: ignore`
markers.

---

## What the first run found, and what was fixed

The initial scan (before the Vercel/Neon migration) reported **1,398 findings**
across 239 files with a weighted deficit score of **25.9/100**. Findings fixed
in this pass:

| Finding | Where | Fix |
| --- | --- | --- |
| 557 × `runtime_unavailable_dependency` | every Django module | false positive; documented in `.slopconfig.yaml` and the rule disabled with the reason |
| 6 × `phantom_import` | `accounts/middleware.py`, `accounts/storage_diagnostics.py`, `accounts/views/builders.py` | boto3 is optional now: `accounts/storage_errors.py` resolves the botocore classes lazily |
| 25 × `empty_except` | `proposals/docx_forms.py`, `accounts/views/*`, `proposals/views/wizard.py`, `conf/db.py` | replaced `pass` with `logger.debug`/`logger.warning` and a reason, so a swallowed failure leaves a trace (`_best_effort` in the DOCX builder) |
| 15 × `exact_duplicate_pair` | `accounts/forms.py`, `accounts/views/dashboards.py`, `details/models.py`, `proposals/models.py` | extracted `TrimmedTemplateTextMixin`, `TemplateLibraryFormMixin`, `UniqueUsernameMixin`, `CampusStructureMixin.clean`, `ReportingPeriodMixin`, `SexDisaggregatedMixin`, `ReviewRoundScopedModel`; `dashboard` delegates to `dashboard_redirect` |
| 6 × `pass_placeholder` | `proposals/views/constants.py`, four migrations | the read-only wizard-step sequence now raises `TypeError`; migrations are excluded as generated files |
| 6 × `return_constant_stub` + 3 × `interface_only_class` | `accounts/admin.py`, `details/admin.py` | `ReadOnlyAuditAdmin` / `SingletonAdmin` in `accounts/admin_utils.py` express "audit rows are never editable" once instead of six bare `return False`s |
| 1 × `placeholder_variable_naming` | `proposals/moa_docx.py` | `r1…r9` renamed to `ispsc_name_run`, `partner_representative_run`, … |
| 1 × `ignored_parameter` | `accounts/permissions.py` | the unused `proposal` argument is now `_proposal` with a docstring explaining why it stays in the signature |
| 3 × `nested_complexity` | `proposals/views/implementation.py`, `proposals/docx_forms.py`, `proposals/views/wizard.py` | the implementation tracker was split into `_handle_implementation_post`, `_handle_document_action`, `_save_documentation_photos`, `_change_implementation_stage` and `_implementation_context`; the wizard split is below |

Result after that pass: **67 findings, no criticals, no duplicate functions, no
stubs**, weighted deficit **14.29/100**, logic density **76 %**.

### The wizard view

`proposals/views/wizard.py` was the worst single file (deficit 50, "priority"
68.75) because one view held four different 20-branch `if step == N` chains:

| Was | Now |
| --- | --- |
| `proposal_wizard`, complexity **148**, depth 5 | complexity 20; the view authorises, builds context, dispatches and renders |
| the POST body of all 20 steps inline (~340 lines) | one saver per step (`_save_identity_step`, `_save_title_step`, …) behind `_WIZARD_STEP_SAVERS`, with `_WizardSubmission` carrying the request state so every saver has one signature |
| four near-identical "save one text field" branches | `_SINGLE_TEXT_STEPS` + `_save_text_field` |
| `is_step_complete`, complexity 53 | one predicate per step behind `_STEP_COMPLETION_RULES` |
| `_add_step_context_for_get`, complexity 37 | one builder per step behind `_STEP_CONTEXT_BUILDERS` |
| the share/comment/completion tail inline | `_reject_disallowed_post`, `_step_template_name`, `_finish_wizard_post` |

The branch bodies were moved verbatim — no logic was rewritten — and the 368
`proposals` tests pass unchanged. The views themselves then moved to
`proposals/views/wizard_views.py`, because the saved lines pushed `wizard.py`
past the 1,400-line guard in `accounts/tests/test_structure.py` (the same reason
`dynamic_answers.py` and `repeaters.py` exist); `wizard.py` keeps the step model
and its savers, and `proposals.views` imports both.

Result after this pass: **61 findings, no criticals, no duplicate functions, no
stubs**, weighted deficit **13.5/100**; `proposals/views/wizard.py` and
`wizard_views.py` report nothing at all. `quality-baseline.json` records that score so the next commit
cannot quietly undo it.

## Known backlog

These are real and tracked by the gate rather than hidden by it. The worst is
first, so "work on the top of the list" is a reasonable rule:

| Function | Complexity | Note |
| --- | --- | --- |
| `proposals/moa_docx.py :: build_moa_document` | 50, 169 lines | one function per MOA section would mirror what the wizard now does |
| `proposals/docx_forms.py :: _fill_form1_program` | 45, depth 5 | a DOCX table builder; the per-section helpers are the way in |
| `accounts/views/reports.py :: accomplishment_report_create` | 39 | form handling plus report assembly |
| `details/program_directory.py :: _proposal_faculty_credits` | 38 | |
| `proposals/docx_forms.py :: _fill_participants_and_gender`, `_fill_proponents_row`, `_format_inserted_workbook_table`, `_replace_placeholders_in_doc_xml`, `_fill_form1_project` | 28–36 | the DOCX filler is the largest remaining cluster |
| `proposals/views/review.py :: summarize_comments`, `_build_clear_summary_docx` | 35, 36 | |
| `proposals/views/moa.py :: proposal_moa_tracker` | 34 | the MOA equivalent of the wizard work above |
| dashboards (`director_dashboard` 28, `staff_dashboard` 27), `proposal_storage` 29, `_save_dynamic_form_fields` 27, `accounts/models.py :: clean` 26 | 24–29 | each is one branch away from the gate's limit |

Also open: 35 `lint_escape` findings, almost all `# noqa: F401` on the deliberate
re-exports in `accounts/views/__init__.py` and `proposals/views/__init__.py`
(the package contract `accounts/tests/test_structure.py` enforces: a view name
must be importable from the package, so the `noqa` documents why the import has
no local reader).
