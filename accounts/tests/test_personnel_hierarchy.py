"""The reporting line, from the admin's forms to the public chart.

`details/tests.py` covers the hierarchy itself; this is the part an admin and a
visitor meet: the two editors that set who reports to whom, the move buttons that
arrange a branch, and the public section that turns into an organizational chart
the moment the first link exists — and stays the grid of photos it always was
until then.
"""

from django.test import TestCase
from django.urls import reverse

from accounts.models import Profile
from details.models import PageSection, Personnel

from . import factories

DENIED = (302, 403)


def person(name, position="Staff", supervisor=None, order=None, photo=""):
    created = Personnel.objects.create(
        name=name, position=position, photo=photo, supervisor=supervisor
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

        move = response.context["personnel"]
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
        self.assertContains(response, "Listed in chart order")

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
        response = self.client.get(reverse("details_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        start = html.index('id="personnel"')
        return html[start:html.index("</section>", start)]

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
        """A section limit cuts the list, not the tree. With Ben moved to the end
        of his branch and the limit set to two, Carla's supervisor is the one
        left out — she becomes a top-level box instead of vanishing with him."""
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
        self.assertEqual(html.count("nx-org__branch"), 2)

    def test_the_chart_still_uses_the_photo_fallback(self):
        html = self.section()

        self.assertIn("nx-photo", html)
        self.assertIn("nx-photo__fallback", html)
        self.assertIn('data-state="missing"', html, "nobody in the team has a stored photo")
