"""Give personnel a reporting line, and number the order they already had.

``supervisor`` is nullable and ``SET_NULL``: deleting a supervisor moves the
people below them to the top level instead of taking the branch with it, which
is what keeps a roster on the site when one person leaves it.

``order`` starts at 0 for every existing row, so the second step numbers them
1..n in primary-key order — the order the section already rendered them in. The
chart reads ``order`` first and ``pk`` second, so this changes nothing visible;
it just means the first "move left" is a swap of two real positions rather than
a renumbering of the whole table.
"""

import django.db.models.deletion
from django.db import migrations, models


def number_the_existing_line(apps, schema_editor):
    Personnel = apps.get_model("details", "Personnel")
    for position, person in enumerate(Personnel.objects.order_by("pk"), start=1):
        person.order = position
        person.save(update_fields=["order"])


def unnumber(apps, schema_editor):
    Personnel = apps.get_model("details", "Personnel")
    Personnel.objects.update(order=0)


class Migration(migrations.Migration):

    dependencies = [
        ('details', '0058_workflow_and_wizard_blocks'),
    ]

    operations = [
        migrations.AddField(
            model_name='personnel',
            name='order',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='personnel',
            name='supervisor',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='direct_reports',
                to='details.personnel',
                verbose_name='reports to',
            ),
        ),
        migrations.RunPython(number_the_existing_line, unnumber),
    ]
