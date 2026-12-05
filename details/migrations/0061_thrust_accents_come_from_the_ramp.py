"""Thrust-card accents come from the ramp, not from a framework's swatch.

The picker offered fifteen hues and stored the class name in the row, so
Tailwind could never see it: only the hues a template happened to use as well
were ever generated, and a card set to Teal rendered with no colour at all. The
seven accents now on offer are the office's own, each contrast-checked against
the paper by scripts/build_tokens.py, and they are safelisted in
frontend/tailwind.config.cjs because a value in a database row is invisible to a
content scan.

Existing rows are remapped onto the nearest accent: the greens onto the brand
and the success green, the cool hues onto info, the warm ones onto warn, the reds
onto err, and gray onto the muted ink. The collapse is the point, a card title
does not need fourteen ways to be coloured, and the title itself still says what
the thrust is.
"""
from django.db import migrations, models

REMAPPED = {
    "text-green-600": "text-brand",
    "text-teal-600": "text-ok",
    "text-lime-600": "text-ok",
    "text-blue-600": "text-info",
    "text-indigo-600": "text-info",
    "text-cyan-600": "text-info",
    "text-purple-600": "text-info",
    "text-violet-600": "text-info",
    "text-yellow-500": "text-warn",
    "text-amber-500": "text-warn",
    "text-orange-500": "text-warn",
    "text-red-600": "text-err",
    "text-rose-500": "text-err",
    "text-pink-500": "text-err",
    "text-gray-700": "text-muted",
}


def forward(apps, schema_editor):
    HomeThrust = apps.get_model("details", "HomeThrust")
    default = "text-brand"
    for thrust in HomeThrust.objects.exclude(color_class__in=list(REMAPPED.values())).iterator():
        thrust.color_class = REMAPPED.get(thrust.color_class, default)
        thrust.save(update_fields=["color_class"])


def backward(apps, schema_editor):
    """Leave the accents alone: fifteen hues cannot be recovered from seven."""


class Migration(migrations.Migration):

    dependencies = [
        ('details', '0060_personnel_group'),
    ]

    operations = [
        migrations.RunPython(forward, backward),
        migrations.AlterField(
            model_name='homethrust',
            name='color_class',
            field=models.CharField(choices=[('text-brand', 'Brand green'), ('text-ok', 'Green'), ('text-info', 'Blue'), ('text-warn', 'Amber'), ('text-err', 'Red'), ('text-maroon', 'Maroon'), ('text-muted', 'Gray')], default='text-brand', help_text='Accent colour for the card title.', max_length=40),
        ),
    ]
