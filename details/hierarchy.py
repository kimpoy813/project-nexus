"""The reporting line behind the personnel organizational chart.

One self-referential link — ``Personnel.supervisor`` — is the whole data model:
everybody with no supervisor is a top-level box, and the chart is the tree those
links make. Alongside it, ``Personnel.group`` splits the same roster into the
bands the public section draws — Leadership, Chiefs, Coordinators, Staff — and
each band is a tier of the one chart: a heading the tier hangs from, its own
reporting lines nested under it, and a connector to the band above when that is
where its people report. Everything that has to be true about that line and that
split lives here, so the public block, both admin editors and the Django admin
all ask the same code rather than each growing their own idea of what a
hierarchy is.

Two things are worth being explicit about.

*Loops.* "A reports to B" and "B reports to A" draw nothing: the chart has no
way to show a cycle, and a template that recursed into one would not stop. So a
link is refused when the proposed supervisor is the person themselves or already
somewhere below them — in the select's options (not offered), in
:func:`assign_supervisor` (refused with a sentence the admin can act on), and in
``Personnel.clean()`` (refused for the Django admin and any ModelForm).

*Disappearing people.* A supervisor can be deleted, and a section can cap how
many people it shows. In both cases the person below keeps their own record;
only the link is gone. :func:`build_forest` therefore treats anyone whose
supervisor is missing from the set it was given as a top-level box, so nobody
quietly drops off the site because of where they sat in the chart. Banding
cannot drop anybody either: :func:`bands` puts a value that is not one of the
four into the default band, and the only thing left undrawn is a band that
genuinely has nobody in it. A tier connector is drawn only when the people in it
really do report into the band above, so a link the page cannot show is left
out rather than invented.

The table is a team roster — tens of rows, not thousands — so the helpers read
the whole ``(pk, supervisor_id)`` mapping once and walk it in Python instead of
issuing a query per level.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

#: What the admin is told, in the words the form shows.
SELF_MESSAGE = "A person cannot report to themselves."
CYCLE_MESSAGE = (
    "{supervisor} already reports to {person}, so this would make a loop the "
    "chart cannot draw. Pick someone else, or leave the field empty."
)
MISSING_MESSAGE = "That supervisor no longer exists. Choose another, or leave the field empty."

#: Posted values that mean "no supervisor" rather than a missing choice.
EMPTY_VALUES = ("", "none", "null", "0")


class HierarchyError(ValueError):
    """A reporting line the chart could not draw."""


class Node:
    """One box in the chart: the person, and the boxes below them.

    ``children`` is what the block template recurses into, ``depth`` is what the
    admin's own lists indent by.
    """

    __slots__ = ("person", "children", "depth")

    def __init__(self, person, depth=0):
        self.person = person
        self.children = []
        self.depth = depth

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<Node {self.person!s} reports={len(self.children)}>"


def _links():
    """``{pk: supervisor_id}`` for the whole roster, in one query."""
    from .models import Personnel

    return dict(Personnel.objects.values_list("pk", "supervisor_id"))


def _children_by_parent(links):
    children = {}
    for pk, supervisor_id in links.items():
        if supervisor_id is not None:
            children.setdefault(supervisor_id, []).append(pk)
    return children


def descendant_ids(person, links=None):
    """Every primary key below ``person``, however many levels down."""
    if person is None or not person.pk:
        return set()
    links = _links() if links is None else links
    children = _children_by_parent(links)

    found = set()
    queue = [person.pk]
    while queue:
        for child in children.get(queue.pop(), ()):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def would_create_cycle(person, supervisor):
    """True when ``person.supervisor = supervisor`` would close a loop.

    A loop happens when the proposed supervisor is the person themselves or
    already sits somewhere below them, so the question is whether *supervisor*
    is one of *person*'s descendants — the stored links, not the one being
    proposed, which is what makes the check independent of the write.
    """
    if person is None or supervisor is None or not person.pk:
        return False
    if supervisor.pk == person.pk:
        return True
    return supervisor.pk in descendant_ids(person)


def validate_supervisor(person):
    """Raise :class:`HierarchyError` unless the person's link can be drawn.

    ``Personnel.clean()`` calls this, so the Django admin and any ModelForm get
    the same refusal the dashboard editors do.
    """
    supervisor = person.supervisor
    if supervisor is None:
        return
    if person.pk and supervisor.pk == person.pk:
        raise HierarchyError(SELF_MESSAGE)
    if would_create_cycle(person, supervisor):
        raise HierarchyError(
            CYCLE_MESSAGE.format(supervisor=supervisor.name, person=person.name)
        )


def assign_supervisor(raw, person=None):
    """Resolve one posted ``supervisor`` value.

    Returns ``(supervisor, "")`` when the link is sound — ``supervisor`` is
    ``None`` for "reports to nobody" — or ``(None, message)`` when it is not, in
    the sentence the admin should read. Callers decide what to do with either:
    the dashboard editors show the message and keep the form open.
    """
    from .models import Personnel

    value = str(raw if raw is not None else "").strip()
    if value.lower() in EMPTY_VALUES:
        return None, ""
    try:
        pk = int(value)
    except (TypeError, ValueError):
        return None, MISSING_MESSAGE

    try:
        supervisor = Personnel.objects.get(pk=pk)
    except Personnel.DoesNotExist:
        return None, MISSING_MESSAGE

    if person is not None and person.pk:
        if supervisor.pk == person.pk:
            return None, SELF_MESSAGE
        if would_create_cycle(person, supervisor):
            return None, CYCLE_MESSAGE.format(
                supervisor=supervisor.name, person=person.name
            )
    return supervisor, ""


def build_forest(people):
    """Nested :class:`Node` objects, top level first, in reading order.

    ``people`` may be a list or a queryset. Anyone whose supervisor is not in it
    becomes a top-level box rather than being dropped — see the module docstring.
    """
    nodes = {person.pk: Node(person) for person in people}
    roots = []
    for person in people:
        node = nodes[person.pk]
        parent = nodes.get(person.supervisor_id) if person.supervisor_id else None
        if parent is None or parent is node:
            roots.append(node)
        else:
            parent.children.append(node)
    _sort_and_depth(roots)
    return roots


def _sort_and_depth(nodes, depth=0):
    """Order each level the way the admin arranged it, and note how deep it is."""
    nodes.sort(key=lambda node: (node.person.order or 0, node.person.pk))
    for node in nodes:
        node.depth = depth
        _sort_and_depth(node.children, depth + 1)


def flatten_forest(forest):
    """``(person, depth)`` pairs in chart order, for the admin's own lists."""
    flat = []

    def walk(nodes):
        for node in nodes:
            flat.append((node.person, node.depth))
            walk(node.children)

    walk(forest)
    return flat


def has_hierarchy(people):
    """True once anybody in the roster reports to anybody.

    This is the section's one switch between the organizational chart and the
    plain grid of faces, and it is asked of the whole roster rather than of one
    band: a roster nobody has linked yet looks exactly as it did before the
    reporting line existed, and the first link turns *every* band into a tier of
    the chart. Asking band by band instead would leave the section drawing a
    chart beside a photo grid — two visual languages on one page — the moment
    the office linked two people who sit in different bands.

    A link that crosses bands counts. It cannot be drawn person to person, since
    the two people are listed under different headings, so :func:`bands` draws it
    as the connector between those two tiers, which is the same claim at the only
    level the page can show it.
    """
    # An unsaved person has no supervisor_id either, so nothing here mistakes
    # "nobody" for a link.
    return any(person.supervisor_id is not None for person in people)


def _by_band(items, group_of):
    """``[(key, label, [items…]), …]`` in band order, skipping the empty ones.

    Anything whose band is not one of the four — a row written before the field
    existed, or a value somebody blanked — joins the default band. Silently
    dropping it would take a person off the public page, which is the one thing
    this module refuses to do.
    """
    from .models import Personnel

    labels = dict(Personnel.Group.choices)
    buckets = {key: [] for key in labels}
    for item in items:
        key = group_of(item)
        buckets[key if key in labels else Personnel.Group.STAFF].append(item)
    return [(key, labels[key], buckets[key]) for key in labels if buckets[key]]


def bands(people):
    """The roster split into the tiers the public section draws, in reading
    order — Leadership, Chiefs, Coordinators, Staff.

    One dict per band that has anybody in it:

    ``key``        the group value, for a template that needs to tell bands apart
    ``label``      the heading above the band
    ``people``     its members, in the order the roster was given
    ``tree``       the same members nested by the reporting lines between them
    ``hangs_from`` the label of the band above that this one hangs from, or ``""``

    ``tree`` is what makes a band a tier of the chart rather than a row of
    faces: the reporting lines inside the band are drawn nested, and the tier
    itself hangs from the band above it when ``hangs_from`` names one.
    """
    drawn = []
    above = None
    for key, label, members in _by_band(list(people), lambda person: person.group):
        tree = build_forest(members)
        drawn.append({
            "key": key,
            "label": label,
            "people": members,
            "tree": tree,
            "hangs_from": _hangs_from(tree, above),
        })
        above = (label, {person.pk for person in members})
    return drawn


def _hangs_from(tree, above):
    """The label of the band above when this tier hangs from it, else ``""``.

    Drawn only when it is true of the whole tier: every top-level box in the
    band reports to somebody in the band drawn immediately above it. A box that
    reports to nobody, or to somebody two bands up, leaves the tier standing on
    its own — a connector that is true of three boxes out of four is a claim the
    fourth contradicts, and the office can draw it by setting that fourth
    person's supervisor.
    """
    if not above or not tree:
        return ""
    label, ids = above
    roots = [node.person for node in tree]
    return label if all(person.supervisor_id in ids for person in roots) else ""


def group_rows(rows):
    """:func:`admin_rows` split into the same bands, in the same order.

    The admin's own lists read the way the public section does, so where a row
    sits on the screen is where the person will sit on the page.
    """
    return [
        {"key": key, "label": label, "rows": members}
        for key, label, members in _by_band(rows, lambda row: row["person"].group)
    ]


def apply_group(person, raw):
    """Put ``person`` in the band one posted ``group`` value names.

    Returns the label of the band applied, or ``""`` when the value was not one
    of the four. A select can only post one of them, so anything else is a stale
    form or a hand-made request, and the person keeps the band they had rather
    than being moved to a default nobody chose.
    """
    from .models import Personnel

    labels = dict(Personnel.Group.choices)
    value = str(raw if raw is not None else "").strip()
    if value not in labels:
        return ""
    person.group = value
    return labels[value]


def option_label(person):
    """How one person reads inside a ``<select>``.

    The name alone is not enough: two people on a roster can share one, and the
    person picking a supervisor is choosing between *roles* as much as between
    names, so the position is carried with it. Parentheses rather than a dash
    because the position qualifies the name, and because this copy is read aloud
    by a screen reader, where a dash between two nouns arrives as a break with
    no meaning attached to it. A person with no position recorded is just their
    name, rather than a name followed by an empty pair of brackets.
    """
    name = str(person.name or "").strip()
    position = str(person.position or "").strip()
    return f"{name} ({position})" if position else name


def supervisor_choices(exclude=None):
    """``(pk, label)`` pairs for the "Reports to" select, in chart order.

    ``exclude`` is the person being edited: they and everybody below them are
    left out, so the option that would close a loop is never offered. Depth-first
    order means the list reads the way the chart does.
    """
    from .models import Personnel

    blocked = set()
    if exclude is not None and exclude.pk:
        blocked.add(exclude.pk)
        blocked |= descendant_ids(exclude)

    people = Personnel.objects.exclude(pk__in=blocked).order_by("order", "pk")
    return [
        (person.pk, option_label(person))
        for person, _depth in flatten_forest(build_forest(list(people)))
    ]


def supervisor_choice_map(people):
    """``{pk: [(pk, label), …]}`` for a screen that edits several people at once.

    One read of the reporting line serves every row, instead of a query per
    person the page happens to show.
    """
    from .models import Personnel

    links = _links()
    everybody = list(Personnel.objects.order_by("order", "pk"))
    choices = {}
    for person in people:
        blocked = {person.pk} | descendant_ids(person, links)
        visible = [candidate for candidate in everybody if candidate.pk not in blocked]
        choices[person.pk] = [
            (candidate.pk, option_label(candidate))
            for candidate, _depth in flatten_forest(build_forest(visible))
        ]
    return choices


def admin_rows(people=None):
    """The roster the way the admin's own lists show it.

    One dict per person, in chart order:

    ``person``             the row itself
    ``depth``              how many levels below the top, to indent by
    ``supervisor``         who they report to, or ``None``
    ``reports_count``      how many people report to them
    ``supervisor_choices`` the links that would not close a loop
    ``can_move_left``      whether a neighbour sits before them in their line
    ``can_move_right``     whether one sits after

    The two flags are what the move buttons disable themselves on, so an admin
    cannot click "move left" on the leftmost box of a branch.
    """
    from .models import Personnel

    if people is None:
        people = Personnel.objects.select_related("supervisor").order_by("order", "pk")
    people = list(people)

    forest = flatten_forest(build_forest(people))
    choices = supervisor_choice_map([person for person, _depth in forest])

    # `forest` is depth-first, so collecting primary keys per supervisor as we go
    # leaves each reporting line in the order the chart draws it. The same pass
    # counts the reports each person has, which the roster is already holding —
    # one less query per row than asking the reverse relation.
    lines = {}
    reports = {}
    for person, _depth in forest:
        lines.setdefault(person.supervisor_id, []).append(person.pk)
        if person.supervisor_id is not None:
            reports[person.supervisor_id] = reports.get(person.supervisor_id, 0) + 1

    rows = []
    for person, depth in forest:
        line = lines.get(person.supervisor_id, [])
        index = line.index(person.pk) if person.pk in line else 0
        rows.append({
            "person": person,
            "depth": depth,
            "supervisor": person.supervisor,
            "reports_count": reports.get(person.pk, 0),
            "supervisor_choices": choices.get(person.pk, ()),
            "can_move_left": index > 0,
            "can_move_right": index < len(line) - 1,
        })
    return rows


def move_within_siblings(person, direction):
    """Swap ``person`` with the neighbour beside it in its own reporting line.

    ``direction`` is ``"up"`` or ``"down"`` — left and right on the chart. Only
    people who report to the *same* supervisor are compared, so moving a box
    never lifts it out of its branch. Returns whether anything moved.
    """
    from .models import Personnel

    if direction not in ("up", "down"):
        return False

    siblings = list(
        Personnel.objects.filter(supervisor_id=person.supervisor_id).order_by("order", "pk")
    )
    index = next((i for i, item in enumerate(siblings) if item.pk == person.pk), None)
    if index is None:
        return False
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(siblings):
        return False

    # Number the line first, so two rows that somehow share an order still swap
    # places instead of sorting back the way they were.
    for position, item in enumerate(siblings, start=1):
        if item.order != position:
            item.order = position
            item.save(update_fields=["order"])

    first, second = siblings[index], siblings[other]
    first.refresh_from_db()
    second.refresh_from_db()
    first.order, second.order = second.order, first.order
    first.save(update_fields=["order"])
    second.save(update_fields=["order"])
    logger.debug("Moved %r %s within its reporting line", person.name, direction)
    return True
