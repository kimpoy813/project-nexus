"""
Model-level tests for the content app.

View-level coverage of these models lives in ``accounts/tests/test_cms.py``;
this file covers behaviour that belongs to the models themselves.
"""

from importlib import import_module

from django.test import TestCase

from proposals.views.constants import THRUST_LIST

from .hierarchy import (
    CYCLE_MESSAGE,
    MISSING_MESSAGE,
    SELF_MESSAGE,
    HierarchyError,
    admin_rows,
    apply_group,
    assign_supervisor,
    bands,
    build_forest,
    descendant_ids,
    flatten_forest,
    group_rows,
    has_hierarchy,
    move_within_siblings,
    supervisor_choices,
    validate_supervisor,
    would_create_cycle,
)
from .models import (
    HomeSectionHeading,
    HomeThrust,
    PageSection,
    Personnel,
    SitePage,
    Target,
    WorkflowPhase,
)


class SitePageModelTests(TestCase):
    def test_get_for_returns_the_seeded_page(self):
        page = SitePage.get_for(SitePage.Slug.HOME)
        self.assertEqual(page.slug, "home")

    def test_get_for_creates_a_page_that_is_somehow_missing(self):
        SitePage.objects.filter(slug="programs").delete()

        page = SitePage.get_for(SitePage.Slug.PROGRAMS)
        self.assertEqual(page.slug, "programs")
        self.assertTrue(SitePage.objects.filter(slug="programs").exists())

    def test_visible_sections_excludes_hidden_ones(self):
        page = SitePage.get_for(SitePage.Slug.HOME)
        page.sections.all().delete()
        PageSection.objects.create(page=page, heading="Shown", is_visible=True)
        PageSection.objects.create(page=page, heading="Hidden", is_visible=False)

        headings = list(page.visible_sections.values_list("heading", flat=True))
        self.assertEqual(headings, ["Shown"])


class PageSectionModelTests(TestCase):
    def setUp(self):
        self.page = SitePage.get_for(SitePage.Slug.GALLERY)
        # Pages ship with seeded blocks; these tests are about ordering the
        # sections they create themselves.
        self.page.sections.all().delete()

    def test_order_is_assigned_automatically(self):
        first = PageSection.objects.create(page=self.page, heading="First", order=0)
        second = PageSection.objects.create(page=self.page, heading="Second", order=0)

        self.assertEqual(first.order, 1)
        self.assertEqual(second.order, 2)

    def test_sections_are_ordered_by_their_order_field(self):
        PageSection.objects.create(page=self.page, heading="B", order=2)
        PageSection.objects.create(page=self.page, heading="A", order=1)

        headings = list(self.page.sections.values_list("heading", flat=True))
        self.assertEqual(headings, ["A", "B"])


class HomeThrustModelTests(TestCase):
    def test_new_thrusts_are_appended_to_the_end(self):
        highest = HomeThrust.objects.order_by("-order").first().order

        thrust = HomeThrust.objects.create(title="Appended", order=0)
        self.assertEqual(thrust.order, highest + 1)

    def test_thrusts_are_ordered_by_their_order_field(self):
        titles = list(HomeThrust.objects.values_list("title", flat=True))
        orders = list(HomeThrust.objects.values_list("order", flat=True))
        self.assertEqual(orders, sorted(orders))
        self.assertEqual(titles[0], "Sustainable Community Development and Livelihood Enhancement")


class HomeSectionHeadingModelTests(TestCase):
    def test_as_map_is_keyed_by_section(self):
        mapping = HomeSectionHeading.as_map()

        self.assertIn("thrust", mapping)
        self.assertEqual(mapping["thrust"].subtitle, "Isem Ni Aran")

    def test_get_for_creates_a_missing_section(self):
        HomeSectionHeading.objects.filter(section="sdg").delete()

        row = HomeSectionHeading.get_for(HomeSectionHeading.Section.SDG)
        self.assertEqual(row.section, "sdg")


class TargetModelTests(TestCase):
    def test_actual_total_is_calculated_from_quarters(self):
        target = Target.objects.create(
            year=2026,
            campus="Main Campus",
            metric="programs",
            target=100,
            actual_q1=10,
            actual_q2=20,
            actual_q3=5,
            actual_q4=15,
        )

        self.assertEqual(target.actual_total, 50)
        self.assertEqual(target.completion_percentage, 50)

    def test_actual_total_stays_in_sync_after_an_update_fields_save(self):
        target = Target.objects.create(
            year=2026,
            campus="Urdaneta",
            metric="partners",
            target=30,
            actual_q1=2,
        )

        target.actual_q2 = 3
        target.save(update_fields=["actual_q2"])
        target.refresh_from_db()

        self.assertEqual(target.target, 30)
        self.assertEqual(target.actual_total, 5)

    def test_zero_target_has_no_completion_percentage(self):
        target = Target(target=0, actual_q1=4)
        target.actual_total = target.computed_actual_total()

        self.assertIsNone(target.completion_percentage)


class WorkflowPhaseModelTests(TestCase):
    def test_weight_is_clamped_to_the_0_100_range(self):
        phase = WorkflowPhase.objects.get(key="proposal")

        phase.weight_percent = 250
        phase.save()
        self.assertEqual(phase.weight_percent, 100)

    def test_ordered_visible_excludes_hidden_phases(self):
        phase = WorkflowPhase.objects.get(key="moa")
        phase.is_visible = False
        phase.save()

        keys = list(WorkflowPhase.ordered_visible().values_list("key", flat=True))
        self.assertNotIn("moa", keys)
        self.assertIn("proposal", keys)

    def test_weight_map_follows_an_edit_immediately(self):
        """Uncached on purpose: the rings and the maths read the same rows."""
        self.assertEqual(WorkflowPhase.weight_map()["proposal"], 50)

        phase = WorkflowPhase.objects.get(key="proposal")
        phase.weight_percent = 65
        phase.save()

        self.assertEqual(WorkflowPhase.weight_map()["proposal"], 65)

    def test_a_hidden_phase_still_counts_towards_the_shares(self):
        """Visibility is presentation only; it must not change progress maths."""
        phase = WorkflowPhase.objects.get(key="moa")
        phase.is_visible = False
        phase.save()

        self.assertEqual(WorkflowPhase.phase_shares()["moa"], 0.2)

    def test_shares_always_sum_to_one(self):
        for include_moa in (True, False):
            with self.subTest(include_moa=include_moa):
                self.assertAlmostEqual(
                    sum(WorkflowPhase.phase_shares(include_moa=include_moa).values()),
                    1.0,
                )

    def test_the_moa_share_is_dropped_when_it_is_not_required(self):
        shares = WorkflowPhase.phase_shares(include_moa=False)

        self.assertEqual(shares["moa"], 0)
        # 50 / (50 + 30) and 30 / (50 + 30)
        self.assertAlmostEqual(shares["proposal"], 0.625)
        self.assertAlmostEqual(shares["implementation"], 0.375)

    def test_zeroed_weights_fall_back_to_an_even_split(self):
        WorkflowPhase.objects.update(weight_percent=0)

        shares = WorkflowPhase.phase_shares()
        self.assertAlmostEqual(sum(shares.values()), 1.0)
        self.assertAlmostEqual(shares["proposal"], 1 / 3)


class PersonnelHierarchyTests(TestCase):
    """The reporting line the organizational chart is drawn from.

    A tree with three levels, built once: Ana at the top, Ben reporting to her,
    Carla reporting to Ben. Most of what can go wrong in a hierarchy — a loop, a
    person vanishing when their supervisor is cut, a move that lifts a box out
    of its branch — needs at least that much depth to show up.
    """

    def setUp(self):
        self.ana = Personnel.objects.create(name="Ana Cruz", position="Director", photo="")
        self.ben = Personnel.objects.create(
            name="Ben Reyes", position="Program Lead", photo="", supervisor=self.ana
        )
        self.carla = Personnel.objects.create(
            name="Carla Lim", position="Staff", photo="", supervisor=self.ben
        )

    def names(self, nodes):
        return [node.person.name for node in nodes]

    # ------------------------------------------------------------------ shape

    def test_the_chart_nests_each_person_under_the_one_they_report_to(self):
        forest = build_forest(list(Personnel.objects.select_related("supervisor")))

        self.assertEqual(self.names(forest), ["Ana Cruz"])
        self.assertEqual(self.names(forest[0].children), ["Ben Reyes"])
        self.assertEqual(self.names(forest[0].children[0].children), ["Carla Lim"])

    def test_a_person_with_no_supervisor_is_a_top_of_the_chart(self):
        Personnel.objects.create(name="Solo Santos", position="Consultant", photo="")

        forest = build_forest(list(Personnel.objects.all()))

        self.assertEqual(len(forest), 2, "two boxes hang from nothing")

    def test_somebody_whose_supervisor_is_not_in_the_set_still_shows(self):
        """A deleted supervisor, or one cut off by a section's limit, must not
        take the people below them off the page with it."""
        forest = build_forest([self.carla])

        self.assertEqual(self.names(forest), ["Carla Lim"])

    def test_the_chart_switch_turns_on_with_the_first_link(self):
        self.assertFalse(has_hierarchy([Personnel(name="A"), Personnel(name="B")]))
        self.assertTrue(has_hierarchy(list(Personnel.objects.all())))

    def test_a_link_that_leaves_the_set_still_turns_the_chart_on(self):
        """The switch is asked of the whole roster, not of one band.

        Carla reports to Ben, who is not in the list: a supervisor deleted, or cut
        off by a section's limit. The section is still a chart — every band is
        drawn from the same boxes — and Carla is a top-level box in her own band,
        with no connector to somebody who is not listed.
        """
        self.assertTrue(has_hierarchy([self.carla]))
        self.assertFalse(has_hierarchy([]))

    def test_levels_are_ordered_the_way_the_admin_arranged_them(self):
        zoe = Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)
        dane = Personnel.objects.create(name="Dane", position="Staff", photo="", supervisor=self.ana)
        # Arranged deliberately, not in the order they were added: Dane, who
        # arrived last, stands first in the branch.
        for person, position in ((dane, 1), (self.ben, 2), (zoe, 3)):
            person.order = position
            person.save(update_fields=["order"])

        forest = build_forest(list(Personnel.objects.all()))

        self.assertEqual(self.names(forest[0].children), ["Dane", "Ben Reyes", "Zoe"])

    def test_a_new_person_joins_the_end_of_their_own_branch(self):
        Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)

        line = list(
            Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk")
        )

        self.assertEqual([person.name for person in line], ["Ben Reyes", "Zoe"])

    def test_order_is_per_branch_so_a_second_branch_starts_at_one_again(self):
        other_head = Personnel.objects.create(name="Other Head", position="Dean", photo="")
        Personnel.objects.create(name="Other Report", position="Staff", photo="", supervisor=other_head)

        self.assertEqual(
            Personnel.objects.get(name="Other Report").order, 1,
            "not numbered after Ana's branch, which it does not belong to",
        )

    def test_flattening_keeps_chart_order_and_reports_the_depth(self):
        rows = flatten_forest(build_forest(list(Personnel.objects.all())))

        self.assertEqual(
            [(person.name, depth) for person, depth in rows],
            [("Ana Cruz", 0), ("Ben Reyes", 1), ("Carla Lim", 2)],
        )

    # ------------------------------------------------------------------- loops

    def test_everybody_below_someone_is_found_however_deep(self):
        self.assertEqual(descendant_ids(self.ana), {self.ben.pk, self.carla.pk})
        self.assertEqual(descendant_ids(self.ben), {self.carla.pk})
        self.assertEqual(descendant_ids(self.carla), set())

    def test_a_person_cannot_report_to_themselves(self):
        supervisor, error = assign_supervisor(self.ana.pk, self.ana)

        self.assertIsNone(supervisor)
        self.assertEqual(error, SELF_MESSAGE)

    def test_a_person_cannot_report_to_someone_below_them(self):
        supervisor, error = assign_supervisor(self.carla.pk, self.ana)

        self.assertIsNone(supervisor)
        self.assertIn("Carla Lim", error)
        self.assertIn("Ana Cruz", error)
        self.assertEqual(
            error, CYCLE_MESSAGE.format(supervisor="Carla Lim", person="Ana Cruz")
        )

    def test_a_sound_link_is_returned_ready_to_assign(self):
        supervisor, error = assign_supervisor(self.ana.pk, self.carla)

        self.assertEqual(supervisor, self.ana)
        self.assertEqual(error, "")

    def test_an_empty_choice_means_top_of_the_chart_not_a_missing_one(self):
        for posted in ("", "none", "  ", None):
            with self.subTest(posted=posted):
                self.assertEqual(assign_supervisor(posted, self.carla), (None, ""))

    def test_a_supervisor_that_does_not_exist_is_refused_with_its_own_message(self):
        for posted in ("999999", "not-a-number"):
            with self.subTest(posted=posted):
                self.assertEqual(assign_supervisor(posted), (None, MISSING_MESSAGE))

    def test_the_loop_is_refused_before_it_can_be_written(self):
        self.ana.supervisor = self.carla

        with self.assertRaises(HierarchyError):
            validate_supervisor(self.ana)

    def test_full_clean_refuses_it_too_so_the_django_admin_cannot_save_a_loop(self):
        from django.core.exceptions import ValidationError

        self.ana.supervisor = self.ben

        with self.assertRaises(ValidationError):
            self.ana.full_clean()

    def test_would_create_cycle_sees_the_indirect_loop(self):
        self.assertTrue(would_create_cycle(self.ana, self.carla))
        self.assertFalse(would_create_cycle(self.carla, self.ana))

    def test_the_options_offered_leave_out_the_person_and_everyone_below_them(self):
        solo = Personnel.objects.create(name="Solo Santos", position="Consultant", photo="")

        choices = dict(supervisor_choices(self.ana))

        self.assertEqual(list(choices), [solo.pk], "only someone outside her own branch")
        self.assertNotIn(self.ben.pk, choices, "her own report would close a loop")
        self.assertNotIn(self.carla.pk, choices, "so would her report's report")

    def test_the_options_read_like_the_chart(self):
        choices = supervisor_choices(self.carla)

        self.assertEqual([label for _pk, label in choices], ["Ana Cruz (Director)", "Ben Reyes (Program Lead)"])

    # ------------------------------------------------------- losing a supervisor

    def test_deleting_a_supervisor_leaves_their_people_at_the_top(self):
        self.ben.delete()

        self.carla.refresh_from_db()
        self.assertIsNone(self.carla.supervisor)
        self.assertTrue(Personnel.objects.filter(pk=self.carla.pk).exists())

    def test_deleting_the_head_of_the_chart_leaves_the_whole_branch_standing(self):
        self.ana.delete()

        self.ben.refresh_from_db()
        self.carla.refresh_from_db()
        self.assertIsNone(self.ben.supervisor)
        self.assertEqual(self.carla.supervisor, self.ben, "the branch below is untouched")

    def test_moving_to_another_branch_joins_the_end_of_it(self):
        self.carla.supervisor = self.ana
        self.carla.order = 0  # what the editors do when the supervisor changes
        self.carla.save()

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))

        self.assertEqual([person.name for person in line], ["Ben Reyes", "Carla Lim"])

    # ------------------------------------------------------------------- moving

    def test_moving_right_swaps_with_the_neighbour_in_the_same_branch(self):
        zoe = Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)

        self.assertTrue(move_within_siblings(self.ben, "down"))

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([person.name for person in line], ["Zoe", "Ben Reyes"])

    def test_moving_left_at_the_start_of_a_branch_does_nothing(self):
        self.assertFalse(move_within_siblings(self.ben, "up"))

    def test_moving_right_at_the_end_of_a_branch_does_nothing(self):
        self.assertFalse(move_within_siblings(self.ben, "down"))

    def test_a_move_never_lifts_a_box_out_of_its_branch(self):
        Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)

        move_within_siblings(self.carla, "up")

        self.carla.refresh_from_db()
        self.assertEqual(self.carla.supervisor, self.ben, "still under Ben")

    def test_a_direction_that_is_not_a_direction_is_ignored(self):
        self.assertFalse(move_within_siblings(self.ben, "sideways"))
        self.assertFalse(move_within_siblings(self.ben, ""))

    def test_rows_shared_an_order_still_swap_instead_of_sorting_back(self):
        zoe = Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)
        Personnel.objects.filter(pk__in=[self.ben.pk, zoe.pk]).update(order=5)

        self.assertTrue(move_within_siblings(self.ben, "down"))

        line = list(Personnel.objects.filter(supervisor=self.ana).order_by("order", "pk"))
        self.assertEqual([person.name for person in line], ["Zoe", "Ben Reyes"])

    # -------------------------------------------------------------- admin rows

    def test_the_admin_rows_carry_what_the_tables_render(self):
        zoe = Personnel.objects.create(name="Zoe", position="Staff", photo="", supervisor=self.ana)

        rows = {row["person"].name: row for row in admin_rows()}

        self.assertEqual(list(rows), ["Ana Cruz", "Ben Reyes", "Carla Lim", "Zoe"], "chart order")
        self.assertEqual([rows[name]["depth"] for name in rows], [0, 1, 2, 1])
        self.assertEqual(rows["Ben Reyes"]["supervisor"], self.ana)
        self.assertIsNone(rows["Ana Cruz"]["supervisor"])
        self.assertFalse(rows["Ben Reyes"]["can_move_left"], "first in the branch")
        self.assertTrue(rows["Ben Reyes"]["can_move_right"], "Zoe sits after him")
        self.assertFalse(rows["Zoe"]["can_move_right"], "last in the branch")
        self.assertNotIn(self.ana.pk, dict(rows["Ana Cruz"]["supervisor_choices"]))

    def test_admin_rows_of_an_empty_roster_is_an_empty_list(self):
        Personnel.objects.all().delete()

        self.assertEqual(admin_rows(), [])


class PersonnelBandTests(TestCase):
    """The bands the public section lists people under.

    A band is chosen on the person's own form rather than read off their title,
    so these cover the rules behind the choice: the order the bands read in, a
    band nobody is in, a reporting line that crosses from one band into another,
    and a posted value that is not one of the four.
    """

    def setUp(self):
        self.vp = Personnel.objects.create(
            name="Jocelyn Absolor", position="Vice President", photo="",
            group=Personnel.Group.LEADERSHIP,
        )
        self.director = Personnel.objects.create(
            name="Rose Detran", position="Director for Extension", photo="",
            group=Personnel.Group.LEADERSHIP, supervisor=self.vp,
        )
        # Reports across bands on purpose: the director is in Leadership, so this
        # is the case where a connector would lead to somebody not in the band.
        self.chief = Personnel.objects.create(
            name="Bea Salazar", position="Chief, Training", photo="",
            group=Personnel.Group.CHIEFS, supervisor=self.director,
        )
        self.coordinator = Personnel.objects.create(
            name="Carlo Tan", position="Campus Coordinator", photo="",
            group=Personnel.Group.COORDINATORS,
        )
        self.staff = Personnel.objects.create(
            name="Dana Reyes", position="Project Staff", photo="",
            group=Personnel.Group.STAFF,
        )

    def roster(self):
        """The people still in the roster, so a test that deletes one sees it go.

        Handed over as a list rather than a queryset: `bands` keeps the order it
        is given, and the section is fed a sliced list the same way.
        """
        return [person for person in (self.vp, self.director, self.chief,
                                      self.coordinator, self.staff) if person]

    def band(self, key, people=None):
        for found in bands(self.roster() if people is None else people):
            if found["key"] == key:
                return found
        return None

    def labels(self, people=None):
        return [found["label"] for found in bands(self.roster() if people is None else people)]

    # ------------------------------------------------------------------ order

    def test_the_bands_read_in_the_order_the_section_draws_them(self):
        self.assertEqual(self.labels(), ["Leadership", "Chiefs", "Coordinators", "Staff"])
        self.assertEqual(
            [found["key"] for found in bands(self.roster())],
            ["leadership", "chiefs", "coordinators", "staff"],
        )

    def test_the_bands_read_in_that_order_however_the_roster_is_handed_over(self):
        """Leadership first is the band's place in the page, not the row's."""
        shuffled = [self.staff, self.coordinator, self.chief, self.director, self.vp]

        self.assertEqual(self.labels(shuffled), ["Leadership", "Chiefs", "Coordinators", "Staff"])

    def test_a_band_nobody_is_in_is_not_listed(self):
        self.coordinator.delete()
        self.coordinator = None

        self.assertEqual(self.labels(), ["Leadership", "Chiefs", "Staff"])
        self.assertIsNone(self.band("coordinators"))

    # --------------------------------------------------------- tiers and joins

    def test_a_band_hangs_from_the_one_above_when_its_people_report_into_it(self):
        """The chief reports to the director, who is in Leadership, and she is the
        whole of her band — so the connector between the two tiers is drawn."""
        self.assertEqual(self.band("chiefs")["hangs_from"], "Leadership")

    def test_a_band_whose_people_report_to_nobody_stands_on_its_own(self):
        self.assertEqual(self.band("coordinators")["hangs_from"], "")
        self.assertEqual(self.band("staff")["hangs_from"], "")

    def test_the_top_band_has_nothing_above_it_to_hang_from(self):
        self.assertEqual(self.band("leadership")["hangs_from"], "")

    def test_one_person_who_does_not_report_up_takes_the_connector_off_the_tier(self):
        """A connector is a claim about every box it joins. A second chief who
        reports to nobody means the tier no longer hangs from Leadership: a line
        that is true of one box out of two is a claim the other contradicts."""
        second = Personnel.objects.create(
            name="Nilo Cruz", position="Chief, Finance", photo="",
            group=Personnel.Group.CHIEFS,
        )

        chiefs = self.band("chiefs", [self.chief, second])

        self.assertEqual(chiefs["hangs_from"], "")
        self.assertEqual(
            [node.person.name for node in chiefs["tree"]], ["Bea Salazar", "Nilo Cruz"]
        )

    def test_a_tier_hangs_from_the_band_above_it_and_not_from_one_further_up(self):
        """The coordinator reports to the director, but Chiefs is drawn between
        them. A connector from Chiefs would say something the office never set,
        so the tier stands on its own and the line is left undrawn."""
        self.coordinator.supervisor = self.director
        self.coordinator.save()

        self.assertEqual(self.band("coordinators")["hangs_from"], "")
        self.assertEqual(self.band("chiefs")["hangs_from"], "Leadership")

    def test_a_tier_can_hang_from_above_and_nest_inside_at_the_same_time(self):
        iris = Personnel.objects.create(
            name="Iris Mendoza", position="Coordinator, Livelihood", photo="",
            group=Personnel.Group.COORDINATORS, supervisor=self.coordinator,
        )
        self.coordinator.supervisor = self.chief
        self.coordinator.save()

        coordinators = self.band("coordinators", self.roster() + [iris])

        self.assertEqual(coordinators["hangs_from"], "Chiefs")
        self.assertEqual([node.person.name for node in coordinators["tree"]], ["Carlo Tan"])
        self.assertEqual(
            [node.person.name for node in coordinators["tree"][0].children], ["Iris Mendoza"]
        )

    def test_a_tier_whose_supervisor_was_cut_off_hangs_from_nothing(self):
        """A section's limit can leave the director out of the roster, and then
        the chief's supervisor is not in the band above — not on the page at all,
        so there is nothing for her tier to hang from."""
        self.assertEqual(self.band("chiefs")["hangs_from"], "Leadership")

        listed = [person for person in self.roster()
                  if person.group != Personnel.Group.LEADERSHIP]

        self.assertEqual(bands(listed)[0]["key"], "chiefs")
        self.assertEqual(bands(listed)[0]["hangs_from"], "")

    # ------------------------------------------------------------ chart shape

    def test_a_line_into_another_band_heads_this_one_instead_of_dangling(self):
        chiefs = self.band("chiefs")

        self.assertEqual([node.person.name for node in chiefs["tree"]], ["Bea Salazar"])
        self.assertEqual(chiefs["tree"][0].depth, 0)
        self.assertEqual([node.person.name for node in chiefs["tree"][0].children], [])

    def test_the_line_still_draws_inside_a_band_that_has_one_of_its_own(self):
        second_chief = Personnel.objects.create(
            name="Nilo Cruz", position="Chief, Finance", photo="",
            group=Personnel.Group.CHIEFS, supervisor=self.chief,
        )

        chiefs = self.band("chiefs", [self.chief, second_chief])

        self.assertEqual([node.person.name for node in chiefs["tree"]], ["Bea Salazar"])
        self.assertEqual(
            [node.person.name for node in chiefs["tree"][0].children], ["Nilo Cruz"]
        )

    def test_banding_never_takes_anybody_off_the_page(self):
        listed = [person.name for found in bands(self.roster()) for person in found["people"]]

        self.assertEqual(len(listed), Personnel.objects.count())
        self.assertEqual(
            sorted(listed), sorted(person.name for person in Personnel.objects.all())
        )

    def test_a_band_that_is_not_one_of_the_four_falls_into_staff(self):
        """A row written before the field existed, or a value somebody blanked,
        is still somebody's name on the page — it joins the default band rather
        than being dropped for not matching a choice."""
        self.coordinator.group = "board of trustees"
        self.chief.group = ""

        listed = bands([self.coordinator, self.chief])

        self.assertEqual([found["key"] for found in listed], ["staff"])
        self.assertEqual(
            sorted(person.name for person in listed[0]["people"]),
            ["Bea Salazar", "Carlo Tan"],
        )

    # ------------------------------------------------------------- admin rows

    def test_the_admin_rows_split_into_the_same_bands_in_the_same_order(self):
        grouped = group_rows(admin_rows())

        self.assertEqual([band["label"] for band in grouped], self.labels())
        self.assertEqual([band["key"] for band in grouped], ["leadership", "chiefs",
                                                             "coordinators", "staff"])

    def test_a_grouped_row_still_carries_what_the_table_renders(self):
        leadership = group_rows(admin_rows())[0]

        self.assertEqual(
            [(row["person"].name, row["depth"]) for row in leadership["rows"]],
            [("Jocelyn Absolor", 0), ("Rose Detran", 1)],
        )
        self.assertFalse(leadership["rows"][0]["can_move_left"], "alone at the top")
        self.assertEqual(leadership["rows"][1]["supervisor"], self.vp)

    def test_grouping_an_empty_roster_gives_no_bands_at_all(self):
        Personnel.objects.all().delete()

        self.assertEqual(group_rows(admin_rows()), [])
        self.assertEqual(bands([]), [])

    # ------------------------------------------------------- a posted choice

    def test_a_person_nobody_has_classified_starts_in_staff(self):
        """The default is the bottom band on purpose: a forgotten choice costs
        somebody the top of the section rather than giving a new joiner it."""
        joiner = Personnel.objects.create(name="New Joiner", position="Assistant", photo="")

        self.assertEqual(joiner.group, Personnel.Group.STAFF)
        listed = bands(list(Personnel.objects.all()))
        self.assertEqual(listed[-1]["label"], "Staff")
        self.assertIn(joiner.name, [person.name for person in listed[-1]["people"]])

    def test_a_posted_band_is_the_band_the_person_is_listed_under(self):
        label = apply_group(self.staff, "chiefs")

        self.assertEqual(label, "Chiefs")
        self.assertEqual(self.staff.group, Personnel.Group.CHIEFS)

    def test_a_posted_value_that_is_not_a_band_leaves_the_person_where_they_are(self):
        for posted in ("board", "", "  ", None, "STAFF"):
            with self.subTest(posted=posted):
                self.assertEqual(apply_group(self.coordinator, posted), "")
                self.assertEqual(
                    self.coordinator.group, Personnel.Group.COORDINATORS,
                    "a stale or hand-made post does not move anybody by accident",
                )


class _RosterApps:
    """The migration's ``apps``, pointed at the real model.

    The data step only ever asks for ``details.Personnel``, so this is enough to
    run it against the test database instead of re-implementing what it does.
    """

    def get_model(self, app_label, model_name):
        assert (app_label, model_name) == ("details", "Personnel")
        return Personnel


class PersonnelBandMigrationTests(TestCase):
    """What the migration that adds the field does to the roster already there.

    Those rows are on the public page, so the second step reads each title once
    and puts it in the band the title names. It is a starting point: from there
    the band is whatever the office picked, which is why nothing at runtime reads
    titles again.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = import_module("details.migrations.0060_personnel_group")

    def test_a_title_is_read_into_the_band_it_names(self):
        cases = (
            ("Chief of Staff", "chiefs"),
            ("Chief, Training and Development", "chiefs"),
            ("Campus Coordinator", "coordinators"),
            ("Extension Program Coordinator", "coordinators"),
            ("Vice President for Research, Development, and Extension", "leadership"),
            ("Director for Extension", "leadership"),
            ("Dean, College of Agriculture", "leadership"),
            ("Chancellor", "leadership"),
            ("Head, Livestock Unit", "leadership"),
            ("Project Staff", "staff"),
            ("Research Associate", "staff"),
            ("", "staff"),
            (None, "staff"),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(self.migration.band_for_title(title), expected)

    def test_the_specific_band_wins_when_a_title_names_two(self):
        """Read in order, so a title that names two bands lands in the specific
        one rather than in Leadership, which would otherwise swallow the section:
        a chief who coordinates is a chief, and a coordinator who answers to a
        director is a coordinator."""
        self.assertEqual(self.migration.band_for_title("Chief Coordinator"), "chiefs")
        self.assertEqual(self.migration.band_for_title("Chief of Staff"), "chiefs")
        self.assertEqual(
            self.migration.band_for_title("Coordinator to the Director"), "coordinators"
        )

    def test_the_roster_already_in_the_table_is_banded_by_its_titles(self):
        Personnel.objects.create(
            name="Jocelyn Absolor",
            position="Vice President for Research, Development, and Extension", photo="",
        )
        Personnel.objects.create(name="Bea Salazar", position="Chief, Training", photo="")
        Personnel.objects.create(name="Carlo Tan", position="Campus Coordinator", photo="")
        Personnel.objects.create(name="Dana Reyes", position="Research Associate", photo="")

        self.migration.band_the_existing_roster(_RosterApps(), None)

        self.assertEqual(
            dict(Personnel.objects.values_list("name", "group")),
            {
                "Jocelyn Absolor": "leadership",
                "Bea Salazar": "chiefs",
                "Carlo Tan": "coordinators",
                "Dana Reyes": "staff",
            },
        )

    def test_reversing_the_migration_puts_everybody_back_in_the_default_band(self):
        Personnel.objects.create(
            name="Bea Salazar", position="Chief, Training", photo="",
            group=Personnel.Group.CHIEFS,
        )

        self.migration.unband(_RosterApps(), None)

        self.assertEqual(list(Personnel.objects.values_list("group", flat=True)), ["staff"])
