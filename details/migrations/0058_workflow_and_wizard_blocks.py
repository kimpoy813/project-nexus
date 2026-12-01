"""Make the Workflow and Proposal-checklist Services blocks editable.

``details_servicesectioncopy`` on Supabase held the headings for six Services
sections. Three became ``PageSection`` rows in 0035 (Process flow, Templates,
Forms). The other three stayed hardcoded in
``proposals/templates/services/services_home.html``:

* Workflow - "From proposal to implementation", rings from ``WorkflowPhase``
* Proposal checklist - "{n} sections before submission", steps from the wizard
* Status tracking - "Proposal progress", the per-phase status maps

The third is *not* turned into a block: its cards are built from the proposal
progress maps, which also drive permissions, so the page only renders their
presentation. It stays hardcoded on purpose and is documented as such.

This migration seeds the two blocks that are genuinely content, with the copy
the live site shows, so the template can drop its hardcoded copies and the same
heading cannot exist in two places.
"""

from django.db import migrations, models

#: ``layout -> (heading, subheading, anchor, position)`` for the Services page.
#: Copy is the live ``details_servicesectioncopy`` rows. The Workflow headline
#: "Workflow" is the block's own label, so the heading here is the section H2.
#:
#: ``position`` preserves the order the hardcoded page used - Workflow above
#: the Process flow / Templates / Forms blocks, the checklist below them, and
#: Status tracking (still hardcoded) last. Empty slots are filled by shifting
#: the existing sections down once.
SERVICES_BLOCKS = [
    ("WORKFLOW", "From proposal to implementation",
     "Each ring is that phase's share of overall progress", "workflow", 1),
    ("PROPOSAL_WIZARD", "Proposal checklist",
     "A quick view of the proposal wizard.", "proposal-wizard", 6),
]


def seed_blocks(apps, schema_editor):
    """Add the two blocks once, after anything the office already arranged."""
    SitePage = apps.get_model("details", "SitePage")
    PageSection = apps.get_model("details", "PageSection")

    page = SitePage.objects.filter(slug="services").first()
    if page is None:
        return

    wanted = [
        block for block in SERVICES_BLOCKS
        if not page.sections.filter(layout=block[0]).exists()
    ]
    if not wanted:
        return

    # Make room: sections at or after the first insertion point move down.
    first_slot = min(block[4] for block in wanted)
    for section in page.sections.filter(order__gte=first_slot):
        section.order += len(wanted)
        section.save(update_fields=["order"])

    for layout, heading, subheading, anchor, position in wanted:
        PageSection.objects.create(
            page=page,
            layout=layout,
            heading=heading,
            subheading=subheading,
            anchor=anchor,
            is_visible=True,
            order=position,
        )


def unseed_blocks(apps, schema_editor):
    """Drop only the blocks this migration added, leaving the rest in place."""
    SitePage = apps.get_model("details", "SitePage")
    PageSection = apps.get_model("details", "PageSection")

    page = SitePage.objects.filter(slug="services").first()
    if page is None:
        return
    PageSection.objects.filter(
        page=page, layout__in=[layout for layout, *_ in SERVICES_BLOCKS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('details', '0057_remove_about_site_page'),
    ]

    operations = [
        migrations.AlterField(
            model_name='pagesection',
            name='layout',
            field=models.CharField(choices=[('RICH_TEXT', 'Rich text'), ('CARD', 'Card'), ('CALLOUT', 'Callout / highlight'), ('CTA', 'Call to action'), ('THRUST', 'Extension Thrust cards'), ('PROCESSES', 'Extension Processes'), ('TARGETS', 'Extension Targets'), ('PERSONNEL', 'Extension Personnel'), ('SDG', 'Sustainable Development Goals'), ('ACTIVITIES', 'Extension Activities'), ('TEMPLATES', 'Template Library'), ('PROGRAMS', 'Extension Programs'), ('GALLERY', 'Program Gallery'), ('CAMPUSES', 'Campuses'), ('SYSTEM_PROFILE', 'System profile'), ('WORKFLOW', 'Workflow phases'), ('PROPOSAL_WIZARD', 'Proposal wizard checklist')], default='RICH_TEXT', max_length=20),
        ),
        migrations.RunPython(seed_blocks, unseed_blocks),
    ]
