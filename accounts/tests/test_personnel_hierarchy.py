"""The reporting line, from the admin's forms to the public chart.

`details/tests.py` covers the hierarchy itself; this is the part an admin and a
visitor meet: the two editors that set who reports to whom, the move buttons that
arrange a branch, and the public section that turns into an organizational chart
the moment the first link exists — and stays the grid of photos it always was
until then.
"""

import re

from django.test import TestCase
from django.urls import reverse

from accounts.models import Profile
from details.models import PageSection, Personnel

from . import factories

DENIED = (302, 403)

#: The bands, in the order the section reads them.
BANDS = ("Leadership", "Chiefs", "Coordinators", "Staff")

#: One heading cell per band in the dashboard's own roster table.
ROSTER_BAND = re.compile(r'scope="colgroup"[^>]*>\s*([^<]+?)\s*<')

#: One heading per band in the Home page's nested editor, with its row count.
INLINE_BAND = re.compile(r'bg-primary/5[^>]*>\s*([^<]+?)\s*<span[^>]*>\u00b7\s*(\d+)')


def band_slices(html):
    """``{label: markup}`` for the bands drawn in a rendered section.

    Each band's markup runs from its own heading to the next band's, so a test
    can ask what one band drew without matching against the whole page — which
    is the point, since two bands can draw the same thing differently.
    """
    marks = sorted(
        (html.index(f"<span>{label}</span>"), label) for label in BANDS
        if f"<span>{label}</span>" in html
    )
    return {
        label: html[start:marks[position + 1][0] if position + 1 < len(marks) else len(html)]
        for position, (start, label) in enumerate(marks)
    }


def personnel_section(client):
    """The rendered Extension Personnel section, and nothing else on the page.

    Lifted out of the chart tests so the band tests slice the same markup the
    same way instead of matching against the whole document.
    """
    response = client.get(reverse("details_page"))
    assert response.status_code == 200, response.status_code
    html = response.content.decode()
    start = html.index('id="personnel"')
    return html[start:html.index("</section>", start)]


def person(name, position="Staff", supervisor=None, order=None, photo="", group="staff"):
    created = Personnel.objects.create(
        name=name, position=position, photo=photo, supervisor=supervisor, group=group
    )
    if order is not None:
        created.order = order
        created.save(update_fields=["order"])
    return created


class TeamMixin:
    """Ana at the top, Ben under her, Carla under Ben, Zoe beside Ben."""

    def build_team(self):
        self.ana = person("Ana Cruz", "Director")
        self.ben = person("Ben Reyes", "Program Lead", supervisor=self.ana)
        self.carla = person("Carla Lim", "Staff", supervisor=self.ben)
        self.zoe = person("Zoe Tan", "Staff", supervisor=self.ana)
        return [self.ana, self.ben, self.carla, self.zoe]


class DjangoAdminPersonnelTests(TeamMixin, TestCase):
    """The built-in admin keeps the same reporting-line rules."""

    def setUp(self):
        self.build_team()

    def test_the_supervisor_dropdown_leaves_out_the_branch_below(self):
        from details.admin import PersonnelForm

        ben = list(PersonnelForm(instance=self.ben).fields["supervisor"].queryset)
        carla = list(PersonnelForm(instance=self.carla).fields["supervisor"].queryset)

        self.assertEqual([p.name for p in ben], ["Ana Cruz", "Zoe Tan"])
        self.assertEqual([p.name for p in carla], ["Ana Cruz", "Ben Reyes", "Zoe Tan"],
                         "a leaf can report to anybody but itself")
        self.assertEqual(
            PersonnelForm(instance=self.carla).fields["supervisor"].empty_label,
            "Nobody — top of the chart",
        )

    def test_a_new_person_can_be_attached_to_anybody(self):
        from details.admin import PersonnelForm

        options = list(PersonnelForm().fields["supervisor"].queryset)

        self.assertEqual(len(options), 4)

    def test_the_built_in_admin_form_offers_the_four_bands(self):
        from details.admin import PersonnelForm

        field = PersonnelForm(instance=self.ana).fields["group"]

        self.assertEqual(
            list(field.choices),
            [("leadership", "Leadership"), ("chiefs", "Chiefs"),
             ("coordinators", "Coordinators"), ("staff", "Staff")],
        )
        self.assertEqual(field.initial, "staff")

    def test_the_built_in_admin_form_saves_the_band_it_was_given(self):
        from details.admin import PersonnelForm

        form = PersonnelForm(
            instance=self.ana,
            data={
                "name": "Ana Cruz", "position": "Director", "email": "",
                "group": "leadership", "supervisor": "", "order": 1,
            },
            files={"photo": factories.tiny_image()},
        )

        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        self.ana.refresh_from_db()
        self.assertEqual(self.ana.group, "leadership")

    def test_the_built_in_admin_lists_the_band_and_offers_it_as_a_filter(self):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="band_superadmin", email="band@example.com", password="test-pass-12345"
        )
        user.is_staff = True
        user.is_superuser = True
        user.save(update_fields=["is_staff", "is_superuser"])
        self.ana.group = "leadership"
        self.ana.save(update_fields=["group"])

        response = factories.make_client(user).get("/admin/details/personnel/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Leadership", msg_prefix="the band is a column")
        self.assertContains(response, 'id="changelist-filter"')
        self.assertContains(response, "?group__exact=chiefs", msg_prefix="and a filter to narrow by it")


class PersonnelListTests(TeamMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("hierarchy_admin")

    def setUp(self):
        self.build_team()

    def rows(self):
        response = self.client_admin.get(reverse("personnel_list"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_the_roster_is_listed_in_chart_order_with_its_reporting_line(self):
        response = self.rows()

        content = response.content.decode()
        self.assertLess(content.index("Ana Cruz"), content.index("Ben Reyes"))
        self.assertLess(content.index("Ben Reyes"), content.index("Carla Lim"))
        self.assertContains(response, "Reports to")
        self.assertContains(response, "Top of the chart")

    def test_each_row_is_indented_by_how_deep_it_sits(self):
        response = self.rows()

        for depth in (0, 1, 2):
            self.assertContains(response, f'--nx-depth: {depth}')

    def test_the_move_buttons_give_up_at_the_ends_of_a_branch(self):
        response = self.rows()

        move = [row for band in response.context["personnel_bands"] for row in band["rows"]]
        by_name = {row["person"].name: row for row in move}
        self.assertFalse(by_name["Ben Reyes"]["can_move_left"])
        self.assertTrue(by_name["Ben Reyes"]["can_move_right"])
        self.assertFalse(by_name["Zoe Tan"]["can_move_right"])
        self.assertFalse(by_name["Ana Cruz"]["can_move_left"], "alone at the top")
        self.assertContains(response, "Move left in the chart")

    def test_an_empty_roster_says_so_across_the_wider_table(self):
        Personnel.objects.all().delete()

        response = self.client_admin.get(reverse("personnel_list"))

        self.assertContains(response, 'colspan="6"')
        self.assertContains(response, "No personnel yet.")


class PersonnelFormHierarchyTests(TeamMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("hierarchy_form_admin")

    def setUp(self):
        self.build_team()

    def test_the_form_offers_everybody_else_and_nobody(self):
        response = self.client_admin.get(reverse("personnel_edit", args=[self.carla.id]))

        self.assertContains(response, 'name="supervisor"')
        self.assertContains(response, "Nobody — top of the chart")
        self.assertContains(response, "Ana Cruz — Director")
        self.assertNotContains(response, "Carla Lim — Staff", msg_prefix="not herself")

    def test_the_form_does_not_offer_a_loop(self):
        response = self.client_admin.get(reverse("personnel_edit", args=[self.ana.id]))

        content = response.content.decode()
        select = content[content.index('id="personnel-supervisor"'):]
        select = select[: select.index("</select>")]
        self.assertNotIn("Ben Reyes", select, "her own report")
        self.assertNotIn("Carla Lim", select, "her report's report")

    def test_the_current_supervisor_is_the_one_already_selected(self):
        response = self.client_admin.get(reverse("personnel_edit", args=[self.carla.id]))

        self.assertContains(response, f'value="{self.ben.id}" selected')

    def test_a_new_person_can_be_placed_in_the_chart(self):
        response = self.client_admin.post(
            reverse("personnel_create"),
            {
                "name": "Dane Ocampo",
                "position": "Staff",
                "photo": factories.tiny_image(),
                "supervisor": self.ben.id,
            },
            follow=True,
        )

        self.assertContains(response, "added successfully")
        self.assertEqual(Personnel.objects.get(name="Dane Ocampo").supervisor, self.ben)

    def test_a_new_person_with_no_choice_lands_at_the_top_of_the_chart(self):
        self.client_admin.post(
            reverse("personnel_create"),
            {"name": "Solo Santos", "position": "Dean", "photo": factories.tiny_image(), "supervisor": ""},
            follow=True,
        )

        self.assertIsNone(Personnel.objects.get(name="Solo Santos").supervisor)

    def test_a_posted_loop_is_refused_and_nothing_is_written(self):
        response = self.client_admin.post(
            reverse("personnel_edit", args=[self.ana.id]),
            {"name": "Ana Cruz", "position": "Director", "supervisor": self.carla.id},
            follow=True,
        )

        self.assertContains(response, "would make a loop")
        self.ana.refresh_from_db()
        self.assertIsNone(self.ana.supervisor)

    def test_a_posted_supervisor_that_does_not_exist_is_refused(self):
        response = self.client_admin.post(
            reverse("personnel_create"),
            {
                "name": "Ghost Report",
                "position": "Staff",
                "photo": factories.tiny_image(),
                "supervisor": 999999,
            },
            follow=True,
        )

        self.assertContains(response, "That supervisor no longer exists")
        self.assertFalse(Personnel.objects.filter(name="Ghost Report").exists())

    def test_moving_someone_to_another_branch_puts_them_at_the_end_of_it(self):
        self.client_admin.post(
            reverse("personnel_edit", args=[self.carla.id]),
            {"name": "Carla Lim", "position": "Staff", "supervisor": self.ana.id},
            follow=True,
        )

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([p.name for p in line], ["Ben Reyes", "Zoe Tan", "Carla Lim"])

    def test_a_loop_is_refused_without_losing_the_photo_too(self):
        """The refusal is about the reporting line; the rest of the form is not
        punished for it, and the stored photo is left alone."""
        stored = self.carla.photo.name
        self.client_admin.post(
            reverse("personnel_edit", args=[self.ana.id]),
            {
                "name": "Ana Cruz",
                "position": "Director",
                "supervisor": self.ben.id,
                "photo": factories.tiny_image("not-saved.jpg"),
            },
            follow=True,
        )

        self.ana.refresh_from_db()
        self.assertIsNone(self.ana.supervisor)
        self.assertEqual(self.ana.photo.name, stored)


class PersonnelMoveTests(TeamMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("hierarchy_move_admin")
        cls.faculty_user = factories.make_user("hierarchy_faculty", Profile.ROLE_FACULTY)

    def setUp(self):
        self.build_team()

    def test_moving_right_swaps_two_boxes_in_their_branch(self):
        response = self.client_admin.post(
            reverse("personnel_move", args=[self.ben.id]), {"direction": "down"}
        )

        self.assertRedirects(response, reverse("personnel_list"))
        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([p.name for p in line], ["Zoe Tan", "Ben Reyes"])

    def test_moving_left_puts_a_box_back(self):
        self.client_admin.post(reverse("personnel_move", args=[self.zoe.id]), {"direction": "up"})

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([p.name for p in line], ["Zoe Tan", "Ben Reyes"])

    def test_a_move_cannot_lift_a_box_out_of_its_branch(self):
        self.client_admin.post(reverse("personnel_move", args=[self.carla.id]), {"direction": "up"})

        self.carla.refresh_from_db()
        self.assertEqual(self.carla.supervisor, self.ben)

    def test_a_move_at_the_end_of_a_branch_changes_nothing(self):
        before = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))

        self.client_admin.post(reverse("personnel_move", args=[self.zoe.id]), {"direction": "down"})

        self.assertEqual(
            [p.pk for p in Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk")],
            [p.pk for p in before],
        )

    def test_a_direction_that_is_not_one_is_ignored(self):
        self.client_admin.post(reverse("personnel_move", args=[self.ben.id]), {"direction": "sideways"})

        self.assertEqual(
            [p.name for p in Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk")],
            ["Ben Reyes", "Zoe Tan"],
        )

    def test_moving_is_a_post_so_a_prefetch_cannot_reorder_the_chart(self):
        response = self.client_admin.get(reverse("personnel_move", args=[self.ben.id]))

        self.assertEqual(response.status_code, 405)

    def test_faculty_cannot_reorder_the_chart(self):
        client = factories.make_client(self.faculty_user)

        status = client.post(
            reverse("personnel_move", args=[self.ben.id]), {"direction": "down"}
        ).status_code

        self.assertIn(status, DENIED)


class InlineEditorHierarchyTests(TeamMixin, TestCase):
    """The same reporting line, from the Home page's own nested editor."""

    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("hierarchy_inline_admin")
        cls.faculty_user = factories.make_user("hierarchy_inline_faculty", Profile.ROLE_FACULTY)
        cls.section = PageSection.objects.get(
            page__slug="home", layout=PageSection.Layout.PERSONNEL
        )

    def setUp(self):
        self.build_team()

    def editor(self):
        response = self.client_admin.get(reverse("page_content_edit", args=["home"]))
        self.assertEqual(response.status_code, 200)
        return response

    def test_both_inline_forms_carry_a_reporting_line(self):
        response = self.editor()

        self.assertContains(response, f'id="personnel-supervisor-new-{self.section.id}"')
        self.assertContains(
            response, f'id="personnel-supervisor-{self.carla.id}-{self.section.id}"'
        )

    def test_the_rows_show_where_each_person_sits(self):
        response = self.editor()

        self.assertContains(response, "Reports to Ben Reyes")
        self.assertContains(response, "Top of the chart")
        self.assertContains(response, "Listed by group, then in chart order")

    def test_a_row_knows_how_many_people_report_to_it(self):
        response = self.editor()

        self.assertContains(response, "1 person reports to Ben Reyes")
        self.assertContains(response, "2 people report to Ana Cruz")
        self.assertContains(response, "Nobody reports to Carla Lim yet")

    def test_the_inline_editor_can_place_a_new_person_in_the_chart(self):
        self.client_admin.post(
            reverse("home_inline_personnel_create"),
            {
                "name": "Dane Ocampo",
                "position": "Staff",
                "photo": factories.tiny_image(),
                "supervisor": self.carla.id,
            },
            follow=True,
        )

        self.assertEqual(Personnel.objects.get(name="Dane Ocampo").supervisor, self.carla)

    def test_the_inline_editor_can_move_someone_to_the_top(self):
        self.client_admin.post(
            reverse("home_inline_personnel_update", args=[self.carla.id]),
            {"name": "Carla Lim", "position": "Staff", "supervisor": ""},
            follow=True,
        )

        self.carla.refresh_from_db()
        self.assertIsNone(self.carla.supervisor)

    def test_the_inline_editor_refuses_a_loop(self):
        response = self.client_admin.post(
            reverse("home_inline_personnel_update", args=[self.ben.id]),
            {"name": "Ben Reyes", "position": "Program Lead", "supervisor": self.carla.id},
            follow=True,
        )

        self.assertContains(response, "would make a loop")
        self.ben.refresh_from_db()
        self.assertEqual(self.ben.supervisor, self.ana)

    def test_the_inline_move_buttons_reorder_a_branch(self):
        self.client_admin.post(
            reverse("home_inline_personnel_move", args=[self.zoe.id]), {"direction": "up"}
        )

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([p.name for p in line], ["Zoe Tan", "Ben Reyes"])

    def test_faculty_cannot_reorder_the_chart_from_the_inline_editor(self):
        client = factories.make_client(self.faculty_user)

        status = client.post(
            reverse("home_inline_personnel_move", args=[self.ben.id]), {"direction": "down"}
        ).status_code

        self.assertIn(status, DENIED)


class PublicChartTests(TeamMixin, TestCase):
    """The section draws a chart once a link exists, and a grid until then."""

    def setUp(self):
        self.build_team()

    def section(self):
        return personnel_section(self.client)

    def test_a_roster_with_no_reporting_line_is_still_the_grid_of_photos(self):
        Personnel.objects.update(supervisor=None)

        html = self.section()

        self.assertNotIn("nx-org", html)
        self.assertIn("nx-photo", html, "still the grid of faces, photos and all")
        self.assertIn("Ana Cruz", html)

    def test_the_first_link_turns_the_section_into_a_chart(self):
        html = self.section()

        self.assertIn('class="nx-org"', html)
        self.assertIn("nx-org-scroll", html)
        self.assertNotIn('<div class="grid', html, "the grid is not rendered as well")

    def test_the_chart_has_one_box_per_person_and_nests_the_levels(self):
        html = self.section()

        self.assertEqual(html.count("nx-org__branch"), 4)
        self.assertEqual(html.count("nx-org__card"), 4)
        # Ana > (Ben > Carla, Zoe): two levels of nested list under the top box.
        self.assertGreaterEqual(html.count("<ul>"), 2)

    def test_the_chart_reads_top_down_in_the_order_the_admin_arranged(self):
        html = self.section()

        self.assertLess(html.index("Ana Cruz"), html.index("Ben Reyes"))
        self.assertLess(html.index("Ben Reyes"), html.index("Carla Lim"))

    def test_a_branch_whose_supervisor_was_cut_off_still_appears(self):
        """A section limit cuts the list, not the people in it. With Ben moved to
        the end of his branch and the limit set to two, Carla's supervisor is the
        one left out — she stays on the page at the top of her band instead of
        vanishing with him. Her band then has no line left to draw, so it reads
        as the two faces it is rather than as a chart with a connector to
        somebody who is not listed."""
        section = PageSection.objects.get(
            page__slug="home", layout=PageSection.Layout.PERSONNEL
        )
        self.ben.order = 3
        self.ben.save(update_fields=["order"])
        section.limit_count = 2
        section.save(update_fields=["limit_count"])

        html = self.section()

        self.assertIn("Ana Cruz", html)
        self.assertIn("Carla Lim", html, "still on the page without her supervisor")
        self.assertNotIn("Ben Reyes", html)
        self.assertNotIn("nx-org__branch", html)
        self.assertEqual(html.count('class="nx-photo w-36'), 2, "two cards, both at the top")

    def test_the_chart_still_uses_the_photo_fallback(self):
        html = self.section()

        self.assertIn("nx-photo", html)
        self.assertIn("nx-photo__fallback", html)
        self.assertIn('data-state="missing"', html, "nobody in the team has a stored photo")


class BandedOfficeMixin:
    """An office that uses all four bands, with a reporting line inside two.

    Jocelyn and Rose are Leadership and Rose reports to Jocelyn, so that band
    draws a chart. Bea is a Chief who reports to Rose — a line that leaves her
    own band. Carlo and Iris are Coordinators and Iris reports to Carlo, so that
    band draws a chart too. Dana and Nilo are Staff with no line at all, so that
    band stays the grid of faces. One page therefore has to show two charts, two
    grids, and somebody whose supervisor is listed somewhere else.
    """

    def build_office(self):
        self.jocelyn = person(
            "Jocelyn Absolor", "Vice President for Research, Development, and Extension",
            group="leadership",
        )
        self.rose = person(
            "Rose Detran", "Director for Extension", supervisor=self.jocelyn, group="leadership"
        )
        self.bea = person(
            "Bea Salazar", "Chief, Training", supervisor=self.rose, group="chiefs"
        )
        self.carlo = person("Carlo Tan", "Campus Coordinator", group="coordinators")
        self.iris = person(
            "Iris Mendoza", "Coordinator, Livelihood", supervisor=self.carlo, group="coordinators"
        )
        self.dana = person("Dana Reyes", "Project Staff", group="staff")
        self.nilo = person("Nilo Cruz", "Administrative Staff", group="staff")
        return [self.jocelyn, self.rose, self.bea, self.carlo,
                self.iris, self.dana, self.nilo]


class PublicBandTests(BandedOfficeMixin, TestCase):
    """The section a visitor reads: one labelled band per group."""

    def setUp(self):
        self.build_office()

    def section(self):
        return personnel_section(self.client)

    def test_the_bands_read_in_the_order_the_office_expects(self):
        html = self.section()

        self.assertEqual(list(band_slices(html)), list(BANDS))
        self.assertIn('class="nx-groups"', html)

    def test_every_band_gets_its_own_heading_and_rule(self):
        html = self.section()

        self.assertEqual(html.count('class="nx-group__title"'), 4)
        self.assertEqual(html.count('class="nx-group__rule"'), 4, "one separator per band")
        for label in BANDS:
            with self.subTest(band=label):
                self.assertIn(f"<span>{label}</span>", html)

    def test_a_band_with_a_line_of_its_own_is_a_chart(self):
        slices = band_slices(self.section())

        self.assertIn('class="nx-org"', slices["Leadership"])
        self.assertIn('class="nx-org"', slices["Coordinators"])
        self.assertIn('aria-label="Organizational chart for Leadership"', slices["Leadership"])
        self.assertEqual(slices["Leadership"].count("nx-org__branch"), 2)
        self.assertEqual(slices["Coordinators"].count("nx-org__branch"), 2)

    def test_a_band_without_a_line_stays_the_grid_of_photos(self):
        slices = band_slices(self.section())

        self.assertNotIn("nx-org", slices["Staff"])
        self.assertIn('aria-label="Staff"', slices["Staff"])
        self.assertEqual(slices["Staff"].count('class="nx-photo w-36'), 2)
        self.assertIn("Dana Reyes", slices["Staff"])
        self.assertIn("Nilo Cruz", slices["Staff"])

    def test_a_line_into_another_band_leaves_the_person_heading_their_own(self):
        """Bea reports to Rose, who is listed in Leadership. Bea is not drawn
        under her with a connector that leads out of the band — she heads Chiefs,
        and Rose's own chart stops at Rose."""
        slices = band_slices(self.section())

        self.assertNotIn("Bea Salazar", slices["Leadership"])
        self.assertIn("Bea Salazar", slices["Chiefs"])
        self.assertNotIn("nx-org", slices["Chiefs"], "her band has no line of its own")
        self.assertEqual(slices["Leadership"].count("nx-org__branch"), 2)

    def test_a_band_nobody_is_in_is_not_drawn_at_all(self):
        Personnel.objects.filter(group="chiefs").update(group="staff")

        html = self.section()

        self.assertEqual(list(band_slices(html)), ["Leadership", "Coordinators", "Staff"])
        self.assertEqual(html.count('class="nx-group__title"'), 3)
        self.assertNotIn("<span>Chiefs</span>", html, "no heading for an empty band")
        self.assertIn("Bea Salazar", html, "she is listed, in the band she was moved to")

    def test_everybody_is_listed_exactly_once(self):
        html = self.section()

        for member in (self.jocelyn, self.rose, self.bea, self.carlo,
                       self.iris, self.dana, self.nilo):
            with self.subTest(person=member.name):
                self.assertEqual(html.count(member.name), 1)

    def test_moving_somebody_to_another_band_moves_them_on_the_page(self):
        self.bea.group = "leadership"
        self.bea.save(update_fields=["group"])

        slices = band_slices(self.section())

        self.assertEqual(list(slices), ["Leadership", "Coordinators", "Staff"])
        self.assertIn("Bea Salazar", slices["Leadership"])
        # Her link to the director used to leave the band, which is why she headed
        # it. Inside the band it is a line like any other, so it is drawn.
        self.assertEqual(slices["Leadership"].count("nx-org__branch"), 3)
        self.assertLess(
            slices["Leadership"].index("Rose Detran"), slices["Leadership"].index("Bea Salazar")
        )

    def test_a_band_that_is_not_one_of_the_four_is_still_listed(self):
        """Written straight to the column, the way a row from before the field
        existed or a hand-edited database would be: the person stays on the page,
        in the default band, rather than disappearing from the section."""
        Personnel.objects.filter(pk=self.dana.pk).update(group="")

        slices = band_slices(self.section())

        self.assertIn("Dana Reyes", slices["Staff"])
        self.assertEqual(slices["Staff"].count('class="nx-photo w-36'), 2)


class PersonnelBandListTests(BandedOfficeMixin, TestCase):
    """The dashboard's own roster, split the way the public section is."""

    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("band_list_admin")

    def setUp(self):
        self.build_office()

    def roster(self):
        response = self.client_admin.get(reverse("personnel_list"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_the_roster_is_split_into_the_bands_the_page_draws(self):
        bands = self.roster().context["personnel_bands"]

        self.assertEqual(
            [(band["label"], [row["person"].name for row in band["rows"]]) for band in bands],
            [
                ("Leadership", ["Jocelyn Absolor", "Rose Detran"]),
                ("Chiefs", ["Bea Salazar"]),
                ("Coordinators", ["Carlo Tan", "Iris Mendoza"]),
                ("Staff", ["Dana Reyes", "Nilo Cruz"]),
            ],
        )

    def test_a_heading_row_separates_one_band_from_the_next(self):
        html = self.roster().content.decode()

        self.assertEqual(ROSTER_BAND.findall(html), list(BANDS))

    def test_a_row_keeps_its_place_in_the_chart_inside_its_band(self):
        headings = list(ROSTER_BAND.finditer(self.roster().content.decode()))
        html = headings[0].string
        leadership = html[headings[0].start():headings[1].start()]

        self.assertEqual(leadership.count("nx-tree-indent"), 2, "the band's two rows")
        self.assertIn('style="--nx-depth: 0"', leadership, "the VP at the top of her band")
        self.assertIn('style="--nx-depth: 1"', leadership, "the director indented under her")
        self.assertLess(leadership.index("Jocelyn Absolor"), leadership.index("Rose Detran"))

    def test_a_band_nobody_is_in_has_no_heading_row(self):
        Personnel.objects.filter(group="coordinators").update(group="staff")

        html = self.roster().content.decode()

        self.assertEqual(ROSTER_BAND.findall(html), ["Leadership", "Chiefs", "Staff"])

    def test_the_roster_counts_everybody_once_across_its_bands(self):
        bands = self.roster().context["personnel_bands"]

        self.assertEqual(sum(len(band["rows"]) for band in bands), Personnel.objects.count())


class PersonnelBandFormTests(BandedOfficeMixin, TestCase):
    """The band is chosen on the person's own form, not read off their title."""

    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("band_form_admin")

    def setUp(self):
        self.build_office()

    def options(self, response):
        html = response.content.decode()
        select = html[html.index('id="personnel-group"'):]
        return select[: select.index("</select>")]

    def test_the_form_offers_the_four_bands_and_nothing_else(self):
        response = self.client_admin.get(reverse("personnel_create"))

        select = self.options(response)
        self.assertEqual(re.findall(r'value="([a-z]+)"', select),
                         ["leadership", "chiefs", "coordinators", "staff"])
        self.assertIn('<option value="staff" selected>', select, "a new person starts in Staff")

    def test_the_edit_form_has_the_person_s_own_band_selected(self):
        response = self.client_admin.get(reverse("personnel_edit", args=[self.bea.id]))

        self.assertIn('<option value="chiefs" selected>', self.options(response))

    def test_a_new_person_is_listed_under_the_band_the_form_posted(self):
        response = self.client_admin.post(
            reverse("personnel_create"),
            {
                "name": "Zoe Lim",
                "position": "Chief, Library",
                "photo": factories.tiny_image(),
                "group": "chiefs",
            },
            follow=True,
        )

        self.assertContains(response, "added successfully")
        self.assertEqual(Personnel.objects.get(name="Zoe Lim").group, "chiefs")

    def test_a_new_person_posted_without_a_band_starts_in_staff(self):
        self.client_admin.post(
            reverse("personnel_create"),
            {"name": "Solo Santos", "position": "Assistant", "photo": factories.tiny_image()},
            follow=True,
        )

        self.assertEqual(Personnel.objects.get(name="Solo Santos").group, "staff")

    def test_editing_moves_somebody_into_another_band(self):
        self.client_admin.post(
            reverse("personnel_edit", args=[self.carlo.id]),
            {"name": "Carlo Tan", "position": "Campus Coordinator", "group": "leadership"},
            follow=True,
        )

        self.carlo.refresh_from_db()
        self.assertEqual(self.carlo.group, "leadership")
        self.assertIn("Carlo Tan", band_slices(personnel_section(self.client))["Leadership"])

    def test_a_posted_band_that_is_not_one_of_the_four_changes_nothing(self):
        self.client_admin.post(
            reverse("personnel_edit", args=[self.bea.id]),
            {"name": "Bea Salazar", "position": "Chief, Training", "group": "trustees"},
            follow=True,
        )

        self.bea.refresh_from_db()
        self.assertEqual(self.bea.group, "chiefs", "a hand-made post does not move anybody")

    def test_a_refused_reporting_line_does_not_move_the_band_either(self):
        """The form is refused whole: a loop leaves the reporting line alone, and
        the band chosen in the same post goes with it rather than being saved."""
        response = self.client_admin.post(
            reverse("personnel_edit", args=[self.jocelyn.id]),
            {
                "name": "Jocelyn Absolor",
                "position": "Vice President for Research, Development, and Extension",
                "group": "chiefs",
                "supervisor": self.rose.id,
            },
            follow=True,
        )

        self.assertContains(response, "would make a loop")
        self.jocelyn.refresh_from_db()
        self.assertEqual(self.jocelyn.group, "leadership")
        self.assertIsNone(self.jocelyn.supervisor)


class InlineBandTests(BandedOfficeMixin, TestCase):
    """The same choice, from the Home page's own nested editor."""

    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("band_inline_admin")
        cls.section = PageSection.objects.get(
            page__slug="home", layout=PageSection.Layout.PERSONNEL
        )

    def setUp(self):
        self.build_office()

    def editor(self):
        response = self.client_admin.get(reverse("page_content_edit", args=["home"]))
        self.assertEqual(response.status_code, 200)
        return response

    def test_both_inline_forms_carry_a_band_choice(self):
        response = self.editor()

        self.assertContains(response, f'id="personnel-group-new-{self.section.id}"')
        self.assertContains(
            response, f'id="personnel-group-{self.bea.id}-{self.section.id}"'
        )

    def test_the_inline_editor_lists_the_roster_in_the_same_bands(self):
        html = self.editor().content.decode()

        self.assertEqual(INLINE_BAND.findall(html),
                         [("Leadership", "2"), ("Chiefs", "1"),
                          ("Coordinators", "2"), ("Staff", "2")])

    def test_a_row_sits_under_its_own_band_in_the_inline_editor(self):
        """From one band heading to the next, so the rows between them are the
        ones that band lists — and not the option list the forms also carry."""
        html = self.editor().content.decode()
        headings = {match.group(1): match.start() for match in INLINE_BAND.finditer(html)}
        chiefs = html[headings["Chiefs"]:headings["Coordinators"]]
        # The row's own name line: a row also names the person it reports to and
        # everybody in the supervisor dropdown, so matching the name alone would
        # find Rose inside Bea's row and prove nothing.
        name = 'class="text-sm font-semibold text-slate-900 truncate">'

        self.assertIn(name + "Bea Salazar</p>", chiefs)
        self.assertNotIn(name + "Rose Detran</p>", chiefs,
                         "the director she reports to is listed in Leadership")
        self.assertIn("Reports to Rose Detran", chiefs, "her line is still shown, just not drawn")

    def test_the_inline_editor_can_add_somebody_straight_into_a_band(self):
        self.client_admin.post(
            reverse("home_inline_personnel_create"),
            {
                "name": "Zoe Lim",
                "position": "Chief, Library",
                "photo": factories.tiny_image(),
                "group": "chiefs",
            },
            follow=True,
        )

        self.assertEqual(Personnel.objects.get(name="Zoe Lim").group, "chiefs")

    def test_the_inline_editor_can_move_somebody_to_another_band(self):
        self.client_admin.post(
            reverse("home_inline_personnel_update", args=[self.dana.id]),
            {"name": "Dana Reyes", "position": "Project Staff", "group": "coordinators"},
            follow=True,
        )

        self.dana.refresh_from_db()
        self.assertEqual(self.dana.group, "coordinators")

    def test_an_inline_post_with_a_band_that_is_not_one_leaves_the_person_alone(self):
        self.client_admin.post(
            reverse("home_inline_personnel_update", args=[self.iris.id]),
            {"name": "Iris Mendoza", "position": "Coordinator, Livelihood", "group": "board"},
            follow=True,
        )

        self.iris.refresh_from_db()
        self.assertEqual(self.iris.group, "coordinators")

    def test_a_band_nobody_is_in_is_not_headed_in_the_inline_editor(self):
        Personnel.objects.filter(group="chiefs").update(group="staff")

        html = self.editor().content.decode()

        self.assertEqual(INLINE_BAND.findall(html),
                         [("Leadership", "2"), ("Coordinators", "2"), ("Staff", "3")])
