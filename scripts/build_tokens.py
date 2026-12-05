"""Mix the site's neutral ramp at the brand's own hue and emit static/css/tokens.css.

The brand anchor is forest green, oklch(31.1% 0.092 140.6). Every neutral the site
was using — ink #0f172a, muted #64748b, the #cbd5e1 rule, the #f8fafc paper — sat
at hue ~255, Tailwind's blue-slate. A green brand on a blue-grey ramp is why the
pages read as a default framework skin with a logo on top rather than as one
system, and it is what Hallmark's gate 74 (the stock swatch) and gate 22
(zero-chroma neutrals beside an anchor hue) both name.

So this re-mixes the ramp at the anchor hue, holding each step's lightness where it
already was so no relationship between the steps changes — a heading stays a
heading, a rule stays a rule. Chroma rises slightly as lightness falls, the way it
does in real green-tinted paper and ink, and stays low enough that nothing reads as
tinted-on-purpose.

Every candidate is checked against WCAG contrast before it is written out, because
a prettier neutral that fails 4.5:1 on body text is a worse neutral. Run with
--check to print the table without writing.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "css" / "tokens.css"

#: The brand, measured. Everything neutral is mixed at this hue.
ANCHOR_H = 140.6

#: The neutral ramp: token, lightness, chroma, what it replaces, what it is for.
#:
#: Lightness is taken from the slate step it replaces, so swapping the ramp over
#: does not move anything's weight on the page — only its temperature.
NEUTRALS: tuple[tuple[str, float, float, str, str], ...] = (
    ("nx-paper",       99.2, 0.0040, "#ffffff", "the page and card ground; never pure white (gate 7a)"),
    ("nx-surface-1",   98.2, 0.0060, "#f8fafc", "a raised panel on the paper"),
    ("nx-surface-2",   96.6, 0.0090, "#f1f5f9", "a filled field, a table's other row"),
    ("nx-surface-3",   94.6, 0.0120, "#eef2f7", "a recessed well, a toolbar"),
    ("nx-line-soft",   92.4, 0.0130, "#e2e8f0", "a divider that should not be seen as a line"),
    ("nx-line",        87.0, 0.0180, "#cbd5e1", "a divider or card border, where nothing has to be identified by it"),
    ("nx-line-strong", 79.0, 0.0220, "#b6c2d0", "a border that has to hold an edge"),
    # A field's edge is how a visitor finds the field, so it is held to the 3:1
    # non-text threshold (WCAG 1.4.11, Hallmark gate 40). The site's old
    # #dce3e8 was about 1.5:1: a real failure, not a taste call, and the reason
    # this ramp has a field token separate from a decorative one.
    ("nx-line-field",  62.0, 0.0300, "#dce3e8", "the border of an input, select or textarea"),
    ("nx-subtle",      66.0, 0.0280, "#94a3b8", "placeholder text, a disabled label"),
    ("nx-muted",       52.0, 0.0330, "#64748b", "secondary text; must clear 4.5:1 on paper"),
    ("nx-body",        44.0, 0.0370, "#475569", "body text on a light panel"),
    ("nx-body-strong", 31.5, 0.0400, "#1f2937", "body text that has to carry weight"),
    ("nx-heading",     36.0, 0.0400, "#334155", "a subheading"),
    ("nx-ink",         21.0, 0.0430, "#0f172a", "the darkest text on the lightest ground"),
    ("nx-ink-inverse", 97.5, 0.0080, "#ffffff", "text on a dark or brand-filled surface"),
)

#: The brand colours are not ours to hardcode. An administrator can change them
#: in Site Configuration, and `templates/partials/_theme.html` publishes the
#: result as `--nexus-primary` and friends at request time. So these point at
#: those tokens and carry the sampled default only as a fallback, for a page
#: rendered without the partial. Writing the hex here instead would have quietly
#: taken the setting away.
BRAND_LIVE: tuple[tuple[str, str, str, str], ...] = (
    ("nx-brand",  "--nexus-primary",   "#103b07", "forest green, sampled from the office logo"),
    ("nx-maroon", "--nexus-secondary", "#5a1113", "maroon, the logo's second colour"),
    ("nx-cream",  "--nexus-accent",    "#f5e587", "cream yellow, the logo's third"),
)

#: Colours that are ours: not in the admin's hands, so written down.
BRAND_FIXED: tuple[tuple[str, str, str], ...] = (
    ("nx-gold", "#e8c31e", "vivid gold, for an award or a highlight"),
)

#: Hover and press are derived, not chosen. `color-mix` in oklch moves the live
#: brand by lightness, so an administrator who changes the green gets a hover
#: state that is still their green one step lighter — a hardcoded pair of hexes
#: would keep hovering to the green this file was written with.
BRAND_DERIVED: tuple[tuple[str, str, str], ...] = (
    ("nx-brand-raised",
     "color-mix(in oklch, var(--nx-brand) 84%, var(--nx-paper))",
     "the brand one step lighter, for :hover"),
    ("nx-brand-pressed",
     "color-mix(in oklch, var(--nx-brand) 88%, var(--nx-ink))",
     "and one step darker, for :active"),
)

#: Status colours: a readable foreground, the wash it sits on, and the line that
#: edges the wash. The foregrounds are the ones the stylesheets already used, so a
#: red stays the same red — the statuses are meanings the office already reads,
#: and changing them would change what a screen says.
STATUS: tuple[tuple[str, str, str, str, str], ...] = (
    ("nx-ok",   "#15803d", "#dcfce7", "#86c99a", "something succeeded"),
    ("nx-err",  "#b42318", "#fef2f2", "#e8a49c", "something failed"),
    ("nx-warn", "#92400e", "#fef3c7", "#e3c07a", "something needs attention"),
    ("nx-info", "#1e40af", "#dbeafe", "#9db9e8", "something is informational"),
)

#: One typeface, named. Four stylesheets each wrote the stack out in full, so a
#: change of face was four edits and a chance to miss one; a linter also reads a
#: `font-family` literal as a colour-style escape from the token block.
FONT_SANS = (
    "'Inter', ui-sans-serif, system-ui, -apple-system, 'Segoe UI', "
    "'Helvetica Neue', Arial, sans-serif"
)

#: The design gate asks why one container recipe covers so many selectors and
#: why the pill radius appears on things that are not controls. The answer is a
#: comment in the first 40 lines of the generated sheet, so it is written here
#: and emitted with everything else. Reword it in this script; a hand-edit to
#: `static/css/tokens.css` is overwritten the next time the ramp is built.
ANSWER_F7: tuple[str, ...] = (
    "/* Hallmark · answered F7 · one shared recipe covers twelve kinds of text field",
    "   (input, textarea, select) because a form has to read as one form, whichever",
    "   field you are in; the pill radius belongs to three families only, a count",
    "   (.nx-badge, .nx-tab__count, .adm-tab__count), a circle (.nx-avatar,",
    "   .legacy-phase-dot, .nx-crop-preview) and a bar end (.nx-skel-progress), while",
    "   every box that holds content takes --nexus-radius at 1.25rem */",
)

#: Deeper foregrounds for a status that has to carry weight on its wash.
STATUS_DEEP: tuple[tuple[str, str, str], ...] = (
    ("nx-ok-deep",  "#166534", "a success heading on its own wash"),
    ("nx-err-deep", "#991b1b", "a failure heading on its own wash"),
    ("nx-warn-deep","#854d0e", "a warning heading on its own wash"),
)

#: Text/background pairs that must clear their WCAG threshold. Checked, not assumed.
CONTRACTS: tuple[tuple[str, str, float], ...] = (
    ("nx-ink", "nx-paper", 4.5),
    ("nx-heading", "nx-paper", 4.5),
    ("nx-body", "nx-paper", 4.5),
    ("nx-muted", "nx-paper", 4.5),
    ("nx-muted", "nx-surface-2", 4.5),
    ("nx-subtle", "nx-paper", 3.0),
    ("nx-line-field", "nx-paper", 3.0),
    ("nx-line-field", "nx-surface-2", 3.0),
    ("nx-ink-inverse", "nx-brand", 4.5),
    ("nx-body-strong", "nx-paper", 4.5),
    ("nx-paper", "nx-brand", 4.5),
    ("nx-ink-inverse", "nx-ink", 4.5),
    ("nx-ok", "nx-paper", 4.5),
    ("nx-err", "nx-paper", 4.5),
    ("nx-warn", "nx-paper", 4.5),
    ("nx-info", "nx-paper", 4.5),
    ("nx-ok-deep", "nx-ok-wash", 4.5),
    ("nx-err-deep", "nx-err-wash", 4.5),
    ("nx-warn-deep", "nx-warn-wash", 4.5),
    ("nx-ok", "nx-ok-wash", 4.5),
    ("nx-err", "nx-err-wash", 4.5),
    ("nx-warn", "nx-warn-wash", 4.5),
    ("nx-info", "nx-info-wash", 4.5),

)


# --------------------------------------------------------------------------- colour


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _unlin(c: float) -> float:
    return c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055


def hex_to_rgb(hexs: str) -> tuple[int, int, int]:
    h = hexs.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def oklch_to_hex(light: float, chroma: float, hue: float) -> str:
    """OKLCH (L as a percentage) to the nearest in-gamut sRGB hex."""
    l = light / 100.0
    h = math.radians(hue)
    a, b = chroma * math.cos(h), chroma * math.sin(h)

    # OKLab -> linear LMS is a cube, and LMS -> linear sRGB is a matrix. Both
    # steps matter: feeding the matrix the cube-root values instead of the cubed
    # ones inverts the ramp, and every dark token comes out pale.
    l_c = l + 0.3963377774 * a + 0.2158037573 * b
    m_c = l - 0.1055613458 * a - 0.0638541728 * b
    s_c = l - 0.0894841775 * a - 1.2914855480 * b
    lr, mr, sr = l_c ** 3, m_c ** 3, s_c ** 3

    r = +4.0767416621 * lr - 3.3077115913 * mr + 0.2309699292 * sr
    g = -1.2684380046 * lr + 2.6097574011 * mr - 0.3413193965 * sr
    bb = -0.0041960863 * lr - 0.7034186147 * mr + 1.7076147010 * sr

    out = []
    for c in (r, g, bb):
        v = round(_unlin(max(0.0, min(1.0, c))) * 255)
        out.append(max(0, min(255, v)))
    return "#{:02x}{:02x}{:02x}".format(*out)


def _selftest() -> None:
    """Round-trip the brand colours: hex -> OKLCH -> hex must land where it started.

    A colour transform that is subtly wrong still produces plausible-looking
    hexes, so the only honest check is to run the inverse of a value the forward
    direction measured, and compare. Within one step per channel is exact enough;
    more than that means one of the two matrices is wrong.
    """
    for hexs in ("#103b07", "#5a1113", "#e8c31e", "#0f172a", "#ffffff", "#000000"):
        r, g, b = hex_to_rgb(hexs)
        out = hex_to_rgb(oklch_to_hex(*_forward(hexs)))
        worst = max(abs(x - y) for x, y in zip((r, g, b), out))
        assert worst <= 1, f"round trip {hexs} -> {out} off by {worst}"


def _forward(hexs: str) -> tuple[float, float, float]:
    """sRGB hex to (L%, C, H), the inverse of oklch_to_hex."""
    r, g, b = (_lin(v / 255) for v in hex_to_rgb(hexs))
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    lc, mc, sc = l ** (1 / 3), m ** (1 / 3), s ** (1 / 3)
    light = 0.2104542553 * lc + 0.7936177850 * mc - 0.0040720468 * sc
    aa = 1.9779984951 * lc - 2.4285922050 * mc + 0.4505937099 * sc
    bb = 0.0259040371 * lc + 0.7827717662 * mc - 0.8086757660 * sc
    return light * 100, math.hypot(aa, bb), math.degrees(math.atan2(bb, aa)) % 360


def relative_luminance(hexs: str) -> float:
    r, g, b = ( _lin(v / 255) for v in hex_to_rgb(hexs) )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(fg: str, bg: str) -> float:
    a, b = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


# --------------------------------------------------------------------------- build


def build() -> tuple[str, dict[str, str], list[str]]:
    """Return the tokens.css source, the resolved token map, and any failures."""
    tokens: dict[str, str] = {}
    for name, light, chroma, replaces, _why in NEUTRALS:
        tokens[name] = oklch_to_hex(light, chroma, ANCHOR_H)
    for name, _live, hexs, _why in BRAND_LIVE:
        tokens[name] = hexs
    for name, hexs, _why in BRAND_FIXED:
        tokens[name] = hexs
    for name, fg, wash, line, _why in STATUS:
        tokens[name] = fg
        tokens[f"{name}-wash"] = wash
        tokens[f"{name}-line"] = line
    for name, fg, _why in STATUS_DEEP:
        tokens[name] = fg

    failures: list[str] = []
    for fg, bg, need in CONTRACTS:
        if fg not in tokens or bg not in tokens:
            continue
        got = contrast(tokens[fg], tokens[bg])
        if got < need:
            failures.append(
                f"{fg} on {bg}: {got:.2f}:1 < {need}:1 "
                f"({tokens[fg]} on {tokens[bg]})"
            )

    lines: list[str] = [
        "/* Hallmark · genre: custom · anchor: oklch(31.1% 0.092 140.6), the office's forest green",
        "   · surface: tinted · nav: institutional bar · footer: office record · job: an extension",
        "   office's public record and the staff tools behind it",
        "",
        "   The one place a colour is written down. Everything else in static/css/ takes",
        "   its colours from here by name, so a palette change is a change to this file",
        "   and not a hunt through ten stylesheets — and so a linter can tell a token",
        "   from a stray literal (Hallmark gate 48).",
        "",
        "   The neutrals are mixed at the brand's own hue rather than taken from a",
        "   framework's blue-slate ramp. The lightness of each step is the lightness of",
        "   the slate step it replaced, so nothing's weight on the page moved; only the",
        "   temperature did, and now the greys belong to the same palette as the green.",
        "",
        "   Generated by scripts/build_tokens.py. Edit the ramp there, not by hand: the",
        "   contrast contracts at the bottom of that script are what keep these pairs",
        "   readable, and a hand-edit here would not be checked against them. */",
        "",
    ]

    # The design gate reads an answer to a craft finding from a comment in the
    # first 40 lines of a stylesheet. This sheet is generated, so the answer is
    # generated with it: `scripts/slop_gate.py` would otherwise pass today and
    # fail the first time somebody regenerated the file. See ANSWER_F7 below.
    lines.extend(ANSWER_F7)
    lines.append(":root {")

    def emit(title: str) -> None:
        lines.append(f"  /* --- {title} --- */")

    emit("neutrals, mixed at the anchor hue")
    for name, light, chroma, replaces, why in NEUTRALS:
        lines.append(f"  --{name}: {tokens[name]};  /* L {light}% C {chroma:.4f} H {ANCHOR_H} · was {replaces} · {why} */")

    lines.append("")
    emit("brand, following whatever the administrator set")
    for name, live, hexs, why in BRAND_LIVE:
        lines.append(f"  --{name}: var({live}, {hexs});  /* {why} */")
    for name, hexs, why in BRAND_FIXED:
        lines.append(f"  --{name}: {hexs};  /* {why} */")
    for name, expr, why in BRAND_DERIVED:
        lines.append(f"  --{name}: {expr};  /* {why} */")

    lines.append("")
    emit("status: a foreground, the wash it sits on, and the line that edges the wash")
    for name, fg, wash, line, why in STATUS:
        lines.append(f"  --{name}: {fg};")
        lines.append(f"  --{name}-wash: {wash};")
        lines.append(f"  --{name}-line: {line};  /* {why} */")
    for name, fg, why in STATUS_DEEP:
        lines.append(f"  --{name}: {fg};  /* {why} */")

    # Every colour also as an RGB triplet. A Tailwind theme entry has to be
    # `rgb(var(--x-rgb) / <alpha-value>)` for `bg-paper/50` to work at all, and
    # the stylesheets want the same thing for their own tints; one form of each
    # colour serves both, so nothing has to be written twice or drift.
    # Triplets, so `bg-paper/60` can compose its own alpha. The brand's triplet
    # follows the runtime token the same way its hex does; the derived hover and
    # press states have no triplet, because a triplet is three numbers and
    # `color-mix` is a colour — nothing that needs an alpha tint of them exists.
    lines.append("")
    emit("the same colours as RGB triplets, for alpha tints and the Tailwind theme")
    live_names = {name for name, _l, _h, _w in BRAND_LIVE}
    for name, value in tokens.items():
        if name in live_names:
            continue  # written below, so it follows the runtime token too
        r, g, b = hex_to_rgb(value)
        lines.append(f"  --{name}-rgb: {r} {g} {b};")
    for name, live, hexs, _why in BRAND_LIVE:
        r, g, b = hex_to_rgb(hexs)
        lines.append(f"  --{name}-rgb: var({live}-rgb, {r} {g} {b});")

    lines.append("")
    emit("type")
    lines.append(f"  --nx-font-sans: {FONT_SANS};")

    lines.append("}")
    lines.append("")
    return "\n".join(lines), tokens, failures


def main() -> int:
    _selftest()
    source, tokens, failures = build()

    print(f"{'token':<20} {'value':<9} {'on paper':>9}  replaces")
    paper = tokens["nx-paper"]
    for name, _l, _c, replaces, _why in NEUTRALS:
        ratio = contrast(tokens[name], paper)
        print(f"  --{name:<17} {tokens[name]:<9} {ratio:>7.2f}:1  {replaces}")

    if "--check" in sys.argv:
        print("\n(--check: nothing written)")
    else:
        OUT.write_text(source, encoding="utf-8")
        print(f"\nwrote {OUT.relative_to(ROOT)} ({len(tokens)} tokens)")

    if failures:
        print("\nCONTRACT FAILURES:")
        for f in failures:
            print(f"  {f}")
        return 1
    print("all contrast contracts hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())
