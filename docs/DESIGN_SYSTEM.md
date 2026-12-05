# NExUS shared UI contract

The application keeps its existing institutional identity and workflow-specific
layouts. Pages should share component geometry and hierarchy, not independently
invent buttons, cards, typography and colors.

## Source of truth

- Color ramp: `scripts/build_tokens.py` → `static/css/tokens.css`. The script is
  the only place to edit a color: it derives the whole ramp in OKLCH from one
  brand anchor and checks each token against the contrast contract in
  `CONTRACTS` before writing anything. `python scripts/build_tokens.py --check`
  prints what the file should contain without touching it, and CI fails if the
  committed CSS has drifted from it. Never edit `tokens.css` by hand, and never
  copy one of its hex values into a stylesheet.
- Utility classes: `frontend/tailwind.config.cjs` extends the theme with the
  ramp's names, and those are the only colour utilities a template may use —
  `paper`, `surface`/`-1`/`-2`/`-3`, `line`/`-soft`/`-strong`/`-field`, `ink`
  and `ink-inverse`, `heading`, `body` and `body-strong`, `muted`, `subtle`,
  `brand`, `maroon`, `cream`, `gold`, and `ok`/`err`/`warn`/`info` with `-deep`,
  `-wash` and `-line`. Tailwind's own `gray`, `slate`, `red` and the rest of its
  swatch still resolve, because the theme is extended rather than replaced, but
  using one puts a hue on screen that nobody chose and that no contrast contract
  covers. Rebuild the sheet after changing markup:
  `npm run build --prefix frontend`.
- A colour that is **stored** rather than written in a file is invisible to
  Tailwind's content scan and has to be safelisted in that config. The one case
  today is the thrust-card accent, `details.models.HomeThrust.COLOR_CHOICES`,
  which an editor picks and a database row keeps; `UtilityGenerationTests` checks
  the two lists against each other and against the built sheet.
- The page ground belongs to `body`: `static/css/nexus-ui.css` paints it from the
  ramp (`surface-1` at the edges, `--nexus-bg` in the middle, with the logo's
  cream and brand tints in the top corners). A page wrapper should not paint over
  it with a flat fill — that hides the ground and, if the fill is the same token
  the panels use, takes away the step that tells a card from the page.
- Runtime brand colors: `templates/partials/_theme.html` and `accounts/ui.py`.
  `--nx-brand`, `--nx-maroon` and `--nx-cream` read the admin-editable
  `SiteConfiguration` values and fall back to the ramp, so a token stays a token.
- Shared components: `static/css/nexus-components.css`, loaded **after** legacy
  styles and `extra_head` in `templates/base.html`.
- Fluid layout/gutters: `static/css/nexus-layout.css`.
- Native fields, focus, disabled states: shared UI/component styles. Native
  single-choice select menus use `static/css/nexus-select.css` plus the optional
  `static/js/nexus-select.js` selected-value enhancement. Both
  `templates/base.html` and Django admin's `templates/admin/base_site.html` load
  this layer, including for dynamically inserted controls and AJAX option
  replacement. Do not replace native selects with JavaScript imitations.

| Component | Contract |
|---|---|
| Page heading | `nx-page-header`, `nx-page-title`, `nx-page-description`; actions wrap on narrow screens. Internal titles use a responsive scale and primary color. |
| Action | `nx-btn` plus one of `nx-btn--primary`, `nx-btn--secondary`, `nx-btn--danger`, `nx-btn--context`. Normal actions have 44px minimum height, 12px corners, 14px/600 type. |
| Dense action | Add `nx-btn--compact` only for editor/row actions: 36px minimum height, 13px/600 type. Do not compact the main page action. |
| Icon action | Add `nx-btn--icon` and an accessible name; preserve focus treatment. Icon-only controls also carry `data-nx-tooltip` so the label appears on hover **and** keyboard focus (`static/js/dashboard-views.js` renders one shared bubble on `<body>`, outside the table's scroll wrapper). |
| Icon-only alignment | The icon button is an exact square (`width` = `min-height`, **`padding: 0`**) and the glyph is centred on both axes by the flex container — never by padding, which drifts as soon as the icon size or a legacy spacing utility changes. The button holds exactly one glyph and no text; arrows and other typographic stand-ins are replaced by sprites (`nx-icon-chevron-up`/`-down`). Row-action groups and their cells add the second layer: `.nx-actions` is `align-items: center` and the Actions `td` is `text-right` + `vertical-align: middle`, so each square sits on the row's centre line. |
| Icon glyphs | Every icon is a Heroicons v1.0.6 **20/solid** glyph drawn with `currentColor`, taken from `templates/partials/_icon_sprite.html` and referenced with `<svg class="nx-icon"><use href="#nx-icon-…">`. Row and card actions use the 16px default (`nx-icon`); page-level icon buttons use `nx-icon--lg` (20px). Do not introduce outline/24px glyphs, mixed stroke weights, or a second icon set — the add/edit/delete/drag-handle icons already in the app come from this same set. **Color:** glyphs inherit `currentColor`, and icon-only neutral actions are forced to the brand green (`var(--nexus-primary)`, the color of the nav, tile and auth-panel icons) rather than the slate text color of a secondary button; filled primary actions keep a white glyph and destructive actions keep the rose danger glyph. Reference sheet: `docs/assets/action-icons.png`. |
| Table row actions | Each row action is one `nx-btn--icon nx-btn--compact` square inside `.nx-actions` (`.nx-actions--end` for right-aligned columns): secondary for view/edit/download/reset-style actions (drawn in brand green), primary for the row's main action (white glyph on green), danger for destructive ones (rose glyph). No bare text links ("Edit"/"Delete") in an Actions column. A destructive action is a **POST form**, never a link, and carries `data-nx-confirm="<question>"` only when it cannot be undone (`static/js/nexus-forms.js`); never an inline `onsubmit`/`onclick` handler. Coarse-pointer devices get the 44px target back automatically. |
| Panel | `nx-panel`: 16px corners, shared neutral border, subtle stationary shadow. Optional `nx-panel__header` and `nx-panel__body` provide shared padding. The recipe sets its ground, border, corners and shadow with `!important`, so a Tailwind `bg-*`, `border-*`, `rounded-*` or `shadow-*` class on the same element is dead markup — it never reaches the screen, and it reads as a decision that was made when none was. Two variants exist for the boxes that are not the default: `nx-panel--dashed` for an empty state (dashed `--nx-line-strong` edge, no ground, no shadow) and `nx-panel--warn` for a callout that has to be seen (`--nx-warn-line` on `--nx-warn-wash`). A third shape is a new modifier beside the recipe, not a utility class over it. |
| Table | `nx-table`: shared header/cell rhythm, with a horizontally scrollable wrapper where needed. Preserve numeric alignment. |
| Table alignment | One alignment per column, and the heading must state it: a left-aligned column gets `text-left` on both `th` and `td`, centered figures get `text-center` on both. The **Actions** column is always right-aligned — `text-right` on the heading *and* the cell, with `.nx-actions--end` inside — in every table, including the role-dashboard table view and the inline editors. Every cell in a row shares `vertical-align: middle`, and only `thead th` carries the uppercase heading type; a `<th scope="row">` in the body is data and keeps cell typography. |
| Table/card switch | `.dashboard-view-toolbar` holding two `.dashboard-view-toggle` buttons: one pill track with a thumb that slides under the pressed icon. The switch sits in the panel header (`.dashboard-panel-head`), at the right edge of the section title, on the same row as the heading — not below it above the table; `.dashboard-view-toolbar-slot` marks where `static/js/dashboard-views.js` injects it. Keep the glyphs distinguishable (framed grid with a header row for the table, a pair of content cards for the card view), and keep the accessible names/tooltips. `dashboard-views.js` keeps every proposal table on the page in step and remembers the choice. |
| Proposal gauge card | The speedometer gauge card that first shipped on the faculty dashboard is the card presentation for proposal lists on every role dashboard: a 102px doughnut gauge whose arc is banded into the Proposal/MOA/Implementation phase zones (`nexusPhaseShares()`), with the unfinished portion masked white and the percentage counting up to the proposal's `overall_progress`. The card pairs the gauge with the stage badge, status line, phase legend, lifecycle date, and the section's actions. Proposal tables sit in a `data-proposal-layout` beside these cards so the shared switch flips between them. |
| Badge | `nx-badge`: shared pill geometry/type. Keep semantic status/role colors and a text label; color must not be the only status signal. |
| Password field | Every `input[type=password]` gets the reveal toggle from `static/js/nexus-password.js`; new/changed passwords are rendered by `accounts.forms.password_widget_attrs()`, which adds `autocomplete="new-password"`, the rules list (`data-nx-password-rules="length,number,uppercase"`) and, on a confirmation field, `data-nx-match="<partner id>"`. Opt out with `data-no-password-toggle`; never hand-write the rules into a template. |
| Error summary | `accounts/_form_errors.html` renders `role="alert" tabindex="-1" data-nx-error-summary` with one linked entry per field error, and `static/js/nexus-forms.js` focuses it on load. Include it with `{% include "accounts/_form_errors.html" with form=form %}`; do not write a second summary by hand. |
| Busy form | `form[data-nx-busy]` plus `data-nx-busy-label="Saving…"` on its primary button. The script marks the form `aria-busy`, relabels the button, and disables it after the data set is built (so a submit button's own name/value still posts). |
| Deletion | Administrative deletes snapshot the record and its cascade into the session (`accounts/deletion.py`) before deleting, so `templates/partials/_undo.html` can offer **Undo** for 15 minutes; the countdown is `static/js/nexus-undo.js`. Undoable deletes drop `data-nx-confirm` — the bar is the safety net — while deletes the snapshot cannot make good (storage files, wizard steps, oversized campus cascades) keep it. Both endpoints are POST-only and scoped to the caller's session. |
| Field | Standard native text inputs/selects share 44px minimum height and 12px corners. Dense editor fields and multiline textareas are intentional exceptions. Single-choice select pickers use the native `appearance: base-select` enhancement for the NExUS menu surface, arrow, option hover/focus and selected checkmark; supporting browsers also add the browser-managed `selectedcontent` slot so long selected values truncate cleanly. Unsupported browsers keep the functional native fallback. Never hide the select or duplicate it with a JavaScript menu. |

Example page structure:

```html
<div class="nx-page py-8">
  <header class="nx-page-header">
    <div>
      <h1 class="nx-page-title">Page title</h1>
      <p class="nx-page-description">Purpose or next step.</p>
    </div>
    <div class="nx-page-header__actions">
      <a class="nx-btn nx-btn--primary" href="…">Primary action</a>
    </div>
  </header>
  <section class="nx-panel">
    <div class="nx-panel__body">Content</div>
  </section>
</div>
```

## Intentional differences

Marketing/authentication display headings, dashboard metric layouts, wizard
rails, rich-text content, email and generated/print documents are not flattened
into one admin-page layout. Selection chips, tabs and navigation remain distinct
from submit/delete actions. Context buttons retain their contextual color.

The wizard step list is a native `details` disclosure: initially expanded without
JavaScript; collapsed on small screens when enhanced; expanded at the desktop
breakpoint. In-page step swaps reinitialize this behavior. Do not remove the
no-JavaScript navigation or readonly URL parameters.

Legacy page-specific class names remain for script compatibility. Shared styles
are the visual authority for explicitly annotated components. Do not add new
utility-pattern overrides such as “every white rounded box is a card,” or style
bare `.bg-primary` as a button: those also hit progress bars and decorative UI.
Do not duplicate palette hex values in a new editor stylesheet.

Status used to be painted in as many hues as there were statuses: a proposal in
legal review was yellow, one awaiting revision orange, one in review purple, one
submitted blue, one approved green. Four meanings carry all of them now — `ok`,
`err`, `warn`, `info` — because a badge states its status in words as well, which
the badge contract has always required, so the hue was never the signal and
fifteen of them were never a vocabulary. Where two statuses do land on the same
colour, the label is what tells them apart.

Ranking is the one place a third colour earns its keep, and it is a ramp rather
than three unrelated hues: first takes the gold `warn` wash, second and third step
down through `surface-3` and `surface-2` with the text weight falling to match.
The server renders it in `details/templates/details/blocks/_program_rankings.html`
and Alpine renders the same podium in `static/js/programs-directory.js`; the two
have to agree, because a board can be drawn by either.

## The design gate

`scripts/slop_gate.py` runs Hallmark's checker (`scripts/vendor/sloplint.mjs`,
MIT, provenance and refresh instructions in `scripts/vendor/LICENSES.txt`) over
the application and fails CI on anything it grades as a defect or a tell.

It grades **rendered pages**, not templates, for two reasons. A template carries
markup that never reaches a screen — a Django `{% if %}` branch, an Alpine
`:class` expression, a utility class the shared recipe overrides with
`!important` — and grading that markup reports decisions nobody made. A render
shows only what a visitor gets. It also grades the **hand-written stylesheets
separately**, because the checker groups a document with the stylesheets it can
resolve, and a page in `.slop/` cannot resolve `static/css/`. The generated
`nexus-utilities.css` is excluded from both: it is Tailwind's output, and its
preflight defaults are not this office's decisions.

| Tier | Meaning | Effect |
| --- | --- | --- |
| floor | a defect: an unnamed graphic, a colour outside the ramp, a transition on a property that re-lays-out the page | fails, always |
| reflex | a tell: the thing that makes a page look like it came out of a framework | fails, unless waived in the CSS stamp |
| finish | a craft point: tabular figures, balanced heads, one edge per box | fails until done or answered in the stamp, so a new one forces a decision instead of quietly joining the pile |

A **stamp** is a comment in the first 40 lines of a stylesheet:
`/* Hallmark · answered F7 · why this is right here */`. The reason has to say
something — the checker rejects "intentional", "by design" and their synonyms.
Waivers are capped at three per sheet, because a fourth is a house style and
belongs in this document instead. For the generated ramp the stamp lives in
`ANSWER_F7` in `scripts/build_tokens.py` and is emitted with the tokens, so
regenerating the sheet cannot lose the answer.

What is left prints as a **WARN** and does not block: a check this codebase has
looked at and kept. That list is short on purpose and is only meant to shrink,
and it is down to three things — the navbar's blur and the four modal scrims
behind it, a button's hover lift, and a blockquote's stripe.

The stock Tailwind palette is no longer on it. Every colour utility in a
template, in `static/js`, and in the Python widget attributes now names a token,
so a page cannot pick up a hue nobody chose: `text-muted` rather than
`text-gray-500`, `bg-surface-2` rather than `bg-gray-100`, `border-line-soft`
rather than `border-gray-200`, `text-err` rather than `text-red-600`. The
vocabulary is the ramp in `static/css/tokens.css`, and
`accounts/tests/test_design_system.py` (`UtilityGenerationTests`) fails if a
class the sources use was never generated, which is how a colour goes missing
without anything raising.

```bash
pip install -r requirements.txt          # the render walks real views
python manage.py collectstatic --noinput # DEBUG=False means manifest storage
python scripts/slop_gate.py              # render, lint, gate
python scripts/slop_gate.py --no-render  # lint the snapshots already on disk
python scripts/slop_gate.py --report     # also print every WARN
```

`scripts/slop_render.py` seeds one signed-in user per role into a throwaway
database and renders the 32 screens in `SCREENS` into `.slop/` (gitignored),
rebasing only the stylesheets this office owns into `.slop/.assets/`. The eight
Django admin screens it writes to `.slop-vendor/` are **not linted**: their
markup belongs to a dependency, and forking `admin/base.html` to satisfy a
linter would cost an upstream merge for a finding Django's own authors own.
`slop_gate.py` repeats that list as `CARVE_OUT` and fails if the two drift, so
moving a screen this codebase writes out of the lint takes a second edit and a
reason.

CI runs the gate in the `design` job of `.github/workflows/checks.yml` and keeps
the output as an artifact.

## Regression checklist

1. Use semantic component classes in new templates; rebuild utility assets after
   changing markup (`npm run build --prefix frontend`).
2. Run Django/Node suites and frontend lint. `accounts/tests/test_design_system.py`
   guards adoption/rendering, including the icon set (`ActionIconTests`: every
   symbol is 20/solid `currentColor`, every icon-only action has a tooltip and
   an accessible name) and column alignment (`TableAlignmentTests`: every
   heading matches its cells, every Actions column is right-aligned, and row
   cells share one vertical alignment); `tests/nexus-wizard-navigation.test.cjs`
   guards responsive wizard initialization. Its `TokenReferenceTests` hold the
   part of the token contract a test can see: every custom property a stylesheet
   reads is defined somewhere, and the committed ramp equals what
   `scripts/build_tokens.py` derives.
3. Inspect actual computed styles in a browser, not just template class names.
   Check mobile (390px) and desktop (1440px), including populated/error states.
   In particular, legacy `!important` selectors can defeat an otherwise valid
   new component class, and a utility class on an `nx-panel` element never
   reaches the screen at all.
4. Run `python scripts/slop_gate.py` after anything that changes a page's look.
   A finding it grades FAIL or REFLEX blocks the merge; a craft finding has to be
   either fixed or answered in the sheet's stamp, with a reason that says
   something.
5. Check keyboard focus, disabled/loading behavior, readable labels, long values,
   empty states, primary action visibility, and page-level horizontal overflow.
6. Restart a `--noreload` Django preview after template edits: cached templates
   can otherwise make a successful browser sweep test outdated markup.
7. Check the change against `docs/NIELSEN_HEURISTICS_AUDIT.md`: status feedback,
   confirmation (or undo) for anything destructive, and the error summary are not
   optional decorations. `accounts/tests/test_ux_heuristics.py` and
   `accounts/tests/test_deletion_undo.py` hold down the parts a test can see.

This contract is a compatibility layer, not a claim that every historical local
stylesheet or every legal/document constant has been removed.
