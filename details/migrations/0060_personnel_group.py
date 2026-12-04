"""Give personnel a band to be listed under, and read the ones already there.

``group`` defaults to Staff, which is the least presumptuous place for a person
nobody has classified yet: a forgotten choice costs somebody the top of the
section rather than giving a new joiner it.

The rows already in the table are on the public page, so the second step reads
each one's position title once and puts it in the band that title names — a
chief, a coordinator, or one of the leadership words (director, president, dean,
chancellor, head) — and falls back to the default when a title matches none of
them. That is a starting point rather than a rule the site keeps applying: from
here the band is whatever the admin picked.
"""

from django.db import migrations, models

#: Read in this order, so "Chief of Staff" is a chief and a "Campus Coordinator"
#: is a coordinator rather than leadership.
BANDS_BY_TITLE = (
    (("chief",), "chiefs"),
    (("coordinator",), "coordinators"),
    (("director", "president", "dean", "chancellor", "head"), "leadership"),
    (("staff",), "staff"),
)

DEFAULT_BAND = "staff"


def band_for_title(position):
    title = (position or "").lower()
    for words, band in BANDS_BY_TITLE:
        if any(word in title for word in words):
            return band
    return DEFAULT_BAND


def band_the_existing_roster(apps, schema_editor):
    Personnel = apps.get_model("details", "Personnel")
    for person in Personnel.objects.exclude(position=""):
        band = band_for_title(person.position)
        if person.group != band:
            person.group = band
            person.save(update_fields=["group"])


def unband(apps, schema_editor):
    Personnel = apps.get_model("details", "Personnel")
    Personnel.objects.update(group=DEFAULT_BAND)


class Migration(migrations.Migration):

    dependencies = [
        ('details', '0059_personnel_reporting_line'),
    ]

    operations = [
        migrations.AddField(
            model_name='personnel',
            name='group',
            field=models.CharField(
                choices=[
                    ('leadership', 'Leadership'),
                    ('chiefs', 'Chiefs'),
                    ('coordinators', 'Coordinators'),
                    ('staff', 'Staff'),
                ],
                default='staff',
                help_text='Band this person is listed under on the public page.',
                max_length=20,
            ),
        ),
        migrations.RunPython(band_the_existing_roster, unband),
    ]
