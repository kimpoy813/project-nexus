"""Render the site's screens to static HTML so a design linter can read them.

Django templates are not pages: they are pages with holes in them. A linter that
checks what a visitor's browser actually sees — the words on the screen, the
classes a rendered element carries, whether a heading can wrap — has to read
rendered output, not the template that produced it. So this walks a fixed list of
URLs through the test client and writes each response body to `.slop/`.

It builds its own database. A design gate that depends on whatever rows happen to
be in somebody's development database is not a gate: it passes on one machine and
fails on another for reasons that have nothing to do with the design. Everything
here is created fresh, in a throwaway test database, so the rendered pages are the
same on a laptop, in CI and on a reviewer's branch.

Each screen names the role that sees it. The role dashboards are role-gated, so
rendering all of them as one user follows seven redirects to the same page and
lints it seven times; one user per role renders seven different screens.

Run it with `python scripts/slop_render.py`, or let `scripts/slop_gate.py` call it.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "conf.settings")

#: Where the rendered pages land. Gitignored: it is build output, not source.
OUT_DIR = ROOT / ".slop"

#: Pages this codebase serves but does not author. The same reasoning as `OURS`
#: below, applied to markup instead of stylesheets: Django's own admin renders
#: `admin/base.html` from the installed package, and the only way to change its
#: DOM is to fork all 126 lines of it into this repository — which then carries
#: Django's admin shell, its theme toggle and its nav sidebar, and stops
#: receiving whatever upstream fixes land in them. The admin *is* one of this
#: site's surfaces, so it is retinted onto the same tokens through
#: `static/css/nexus-admin.css` (linted with the rest of the CSS) and it is still
#: rendered here, because a route that has started returning a 500 is a finding
#: this script should report whatever wrote its markup.
#:
#: What it is not is a document whose `<svg>`s, headings and copy this office
#: chose, so its snapshots are written beside the linted set rather than into it.
#: One finding motivates the split today: every admin page ends with
#: `<svg class="base-svgs">`, the symbol library `admin/base.html` hardcodes
#: after `{% block extrabody %}` with no block around it, which an unnamed-graphic
#: check reads as eight unnamed graphics. Django's own CSS sets
#: `.base-svgs { display: none }`, so no user agent renders it and no screen
#: reader reads it — but the fix that says so *in the markup* is not ours to make.
#:
#: `scripts/slop_gate.py` asserts this set is exactly the eight admin screens.
#: A carve-out that can grow silently is worse than the finding it hides, so
#: adding to it means editing that assertion too, in the same commit.
VENDOR_DIR = ROOT / ".slop-vendor"

#: Slugs rendered to `VENDOR_DIR` instead of `OUT_DIR`.
VENDORED = frozenset(slug for slug in (
    "django-admin-index",
    "django-admin-personnel-list",
    "django-admin-personnel-add",
    "django-admin-personnel-change",
    "django-admin-sitepage-list",
    "django-admin-pagesection-list",
    "django-admin-profile-list",
    "django-admin-user-list",
))

#: A snapshot's `<link rel=stylesheet>` hrefs are absolute (`/static/css/…`) and
#: carry collectstatic's content hash, so from a file on disk they resolve
#: nowhere. That matters: the linter reads a document's linked stylesheets into
#: the same context, and a page linted without its CSS is asked whether *it*
#: carries a Hallmark stamp, a reduced-motion block, a focus ring and
#: `overflow-x: clip` — four things this site correctly keeps in shared sheets.
#:
#: So the hrefs are rebased onto copies of the sheets that are ours. Vendored CSS
#: (AOS, the fonts, Django's own admin `base.css`) and Tailwind's generated
#: `nexus-utilities.css` are deliberately left unresolvable: they are not this
#: office's design decisions, and linting Tailwind's preflight for its own
#: default `#e5e7eb` produces findings no one here can act on. What the site
#'  *loads* is still what the snapshot says it loads — only what the linter can
#: *read* is narrowed, and this comment is the record of that choice.
ASSET_DIR = OUT_DIR / ".assets"

#: Stylesheets that belong to this codebase, by the name a rendered page asks for.
OURS = tuple(
    sorted(
        p.name
        for p in (ROOT / "static" / "css").glob("*.css")
        if p.name != "nexus-utilities.css"
    )
)

#: `/static/css/nexus-ui.087726364570.css` → the source name, hash dropped.
ASSET_HREF = re.compile(r'href="/static/css/(?P<stem>[a-z0-9-]+?)(?:[.][0-9a-f]{12})?(?P<ext>[.]css)"')

#: The role each screen is rendered as, mapped to the user that holds it.
ROLES = {
    "admin": "ADMIN",
    "director": "DIRECTOR",
    "faculty": "FACULTY",
    "evaluator": "EVALUATOR",
    "department": "DEPARTMENT_COORDINATOR",
    "campus": "CAMPUS_COORDINATOR",
    "staff": "STAFF",
}

#: Every screen the design has to hold up on: slug, URL, and who is signed in.
#:
#: The public pages are what a visitor reads and need nobody signed in. The
#: dashboards are what staff live in. The Django admin screens are included
#: because they are one of the site's surfaces and were restyled alongside the
#: rest rather than left as a separate skin.
#:
#: Only screens are listed. A URL that redirects to another screen, and an
#: endpoint that answers POST only, render nothing of their own; listing them
#: would lint the same page twice or fail on a method they do not accept.
SCREENS: tuple[tuple[str, str, str | None], ...] = (
    # --- public ---
    ("public-home", "/", None),
    ("public-programs", "/programs/", None),
    ("public-gallery", "/gallery/", None),
    ("public-login", "/login/", None),
    ("public-register", "/register/", None),
    ("public-password-reset", "/password/reset/", None),
    # --- the role dashboards, each as the role that owns it ---
    ("dashboard-admin", "/dashboard/admin/", "admin"),
    ("dashboard-director", "/dashboard/director/", "director"),
    ("dashboard-faculty", "/dashboard/faculty/", "faculty"),
    ("dashboard-evaluator", "/dashboard/evaluator/", "evaluator"),
    ("dashboard-department", "/dashboard/department-coordinator/", "department"),
    ("dashboard-campus", "/dashboard/campus-coordinator/", "campus"),
    ("dashboard-staff", "/dashboard/staff/", "staff"),
    # --- accounts ---
    ("profile-view", "/profile/", "faculty"),
    ("profile-edit", "/profile/edit/", "faculty"),
    ("manage-roles", "/manage-roles/", "director"),
    # --- content editing ---
    ("admin-content", "/admin/content/", "admin"),
    ("admin-pages", "/admin/pages/", "admin"),
    ("admin-page-home", "/admin/pages/home/", "admin"),
    ("admin-personnel", "/admin/personnel/", "admin"),
    ("admin-personnel-create", "/admin/personnel/create/", "admin"),
    ("admin-personnel-edit", "/admin/personnel/1/edit/", "admin"),
    ("admin-sdgs", "/admin/sdgs/", "admin"),
    ("admin-create-account", "/admin/create-account/", "admin"),
    # --- Django admin ---
    ("django-admin-index", "/admin/", "admin"),
    ("django-admin-personnel-list", "/admin/details/personnel/", "admin"),
    ("django-admin-personnel-add", "/admin/details/personnel/add/", "admin"),
    ("django-admin-personnel-change", "/admin/details/personnel/1/change/", "admin"),
    ("django-admin-sitepage-list", "/admin/details/sitepage/", "admin"),
    ("django-admin-pagesection-list", "/admin/details/pagesection/", "admin"),
    ("django-admin-profile-list", "/admin/accounts/profile/", "admin"),
    ("django-admin-user-list", "/admin/auth/user/", "admin"),
)


def seed() -> None:
    """Create the rows the screens need to render with real content in them.

    An empty database renders empty states, and empty states are worth linting —
    but they are not the only thing worth linting, and a screen that renders
    nothing tells the linter nothing. So this fills the screens that would
    otherwise be blank and leaves the genuinely list-shaped ones to show what
    they show when there is nothing in them yet.
    """
    from django.contrib.auth import get_user_model

    from accounts.models import Profile
    from details.models import HomeThrust, Personnel

    user_model = get_user_model()
    for key, role in ROLES.items():
        user = user_model.objects.create_user(
            username=f"slop-{key}",
            email=f"slop-{key}@example.test",
            password="slop-render-only",
            first_name=key.title(),
            last_name="Reviewer",
            is_staff=True,
            is_superuser=(role == "ADMIN"),
        )
        Profile.objects.update_or_create(user=user, defaults={"role": role})

    HomeThrust.objects.create(
        title="Sustainable Community Development and Livelihood Enhancement",
        description="Community-based livelihood programs that strengthen local economies.",
        order=1,
    )
    HomeThrust.objects.create(
        title="Agriculture, Fisheries, and Food Security Extension",
        description="Extension support for farming, fisheries, and food-secure communities.",
        order=2,
    )

    roster = (
        ("Jocelyn S. Absolor", "Vice President for Research, Development, and Extension",
         "leadership", None),
        ("Rose Marie C. Detran", "Director for Extension", "leadership",
         "Jocelyn S. Absolor"),
        ("Marvin M. Galano", "Chief, Monitoring and Impact Assessment Division",
         "chiefs", "Rose Marie C. Detran"),
        ("Michelle M. Mendoza", "Chief, Training Continuing Education Division",
         "chiefs", "Rose Marie C. Detran"),
        ("Christine Joy Curada-Pimentel", "Admin Support Staff", "staff",
         "Marvin M. Galano"),
    )
    made: dict[str, Personnel] = {}
    for name, position, group, boss in roster:
        person = Personnel.objects.create(
            name=name,
            position=position,
            group=group,
            supervisor=made.get(boss) if boss else None,
        )
        made[name] = person


def rebase_assets(html: str) -> str:
    """Point a snapshot's own stylesheets at copies the linter can open.

    Only sheets in `OURS` are rebased; every other href is left exactly as the
    server sent it, which for a file on disk means it resolves to nothing and is
    skipped. See `ASSET_DIR` for why that is the intended behaviour.
    """

    def sub(match: re.Match[str]) -> str:
        name = match.group('stem') + match.group('ext')
        if name not in OURS:
            return match.group(0)
        return 'href=".assets/' + name + '"'

    return ASSET_HREF.sub(sub, html)


def write_assets() -> list[Path]:
    """Copy the codebase's own stylesheets next to the snapshots."""
    if ASSET_DIR.exists():
        shutil.rmtree(ASSET_DIR)
    ASSET_DIR.mkdir(parents=True)
    copied = []
    for name in OURS:
        target = ASSET_DIR / name
        shutil.copyfile(ROOT / "static" / "css" / name, target)
        copied.append(target)
    return copied


def render() -> list[Path]:
    """Write each screen's rendered HTML to `.slop/` and return the paths."""
    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.test import Client
    from django.test.utils import setup_test_environment, teardown_test_environment

    setup_test_environment()
    old_name = connection.creation.create_test_db(verbosity=0, autoclobber=True)
    try:
        seed()
        user_model = get_user_model()
        # SERVER_NAME has to be a host the app accepts; the default test host is,
        # and naming it keeps ALLOWED_HOSTS out of this script's business.
        clients: dict[str | None, Client] = {}
        for key in [None, *ROLES]:
            client = Client(SERVER_NAME="testserver")
            # A screen that raises is a finding, not a reason to stop: the test
            # client re-raises view exceptions by default, which would abort the
            # whole run on the first broken route and hide the rest. Taking the
            # 500 instead lets this report every screen that does not render.
            client.raise_request_exception = False
            if key is not None:
                client.force_login(user_model.objects.get(username=f"slop-{key}"))
            clients[key] = client

        for directory in (OUT_DIR, VENDOR_DIR):
            directory.mkdir(parents=True, exist_ok=True)
            # Clear last run's pages first. A screen that has started failing
            # would otherwise leave yesterday's snapshot behind, and the gate
            # would keep linting a page nobody can reach any more — a silent
            # pass. Both directories, so a screen moved between them cannot
            # leave a copy behind in the one nobody reads.
            for stale in directory.glob("*.html"):
                stale.unlink()
        assets = write_assets()
        written: list[Path] = []
        broken: list[str] = []
        for slug, url, role in SCREENS:
            # follow=True because a redirect that lands somewhere is still a
            # screen somebody sees; the slug says which screen was asked for.
            response = clients[role].get(url, follow=True)
            body = response.content
            final = response.redirect_chain[-1][0] if response.redirect_chain else url
            note = f" via {final}" if final != url else ""
            if response.status_code >= 500 or not body.strip():
                broken.append(f"{url} → {response.status_code}")
                print(f"  BROKE {slug:<32} {response.status_code} {url}{note}")
                continue
            vendored = slug in VENDORED
            path = (VENDOR_DIR if vendored else OUT_DIR) / f"{slug}.html"
            path.write_text(rebase_assets(body.decode("utf-8", "replace")), encoding="utf-8")
            written.append(path)
            flag = " " if response.status_code == 200 else "!"
            where = " (dependency's markup, not linted)" if vendored else ""
            print(f"  wrote{flag}{slug:<31} {response.status_code} {len(body):>9,} bytes{note}{where}")

        if broken:
            print(f"\n{len(broken)} screen(s) did not render:")
            for item in broken:
                print(f"  - {item}")
        return written
    finally:
        connection.creation.destroy_test_db(old_name, verbosity=0)
        teardown_test_environment()


def main() -> int:
    written = render()
    linted = [path for path in written if path.parent == OUT_DIR]
    print(
        f"\n{len(written)} of {len(SCREENS)} screens rendered: {len(linted)} to "
        f"{OUT_DIR.relative_to(ROOT)}/ for linting (+{len(OURS)} stylesheets in "
        f"{ASSET_DIR.relative_to(ROOT)}/), {len(written) - len(linted)} to "
        f"{VENDOR_DIR.relative_to(ROOT)}/ because a dependency writes their markup"
    )
    return 0 if written else 1


if __name__ == "__main__":
    sys.exit(main())
