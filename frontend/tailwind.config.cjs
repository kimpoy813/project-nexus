// Tailwind theme for NExUS.
//
// The colours here are names, not swatches. `text-muted` says what the colour is
// for; `text-gray-500` says only where it came from in somebody else's palette,
// and it is the single loudest tell that a page was assembled rather than
// designed. Every name resolves to a token in static/css/tokens.css, which is
// mixed at the brand's own hue — so the greys on a green-branded site are green
// greys, and changing the palette is a change to one file.
//
// Each token also exists as an RGB triplet, which is what lets `bg-paper/60`
// work: Tailwind has to compose the alpha itself, and it can only do that from
// `rgb(R G B / <alpha-value>)`. Naming the hex instead would silently drop every
// opacity modifier in the codebase.
const tok = (name) => `rgb(var(--nx-${name}-rgb) / <alpha-value>)`;

const font = ['Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'Segoe UI', 'Arial', 'sans-serif'];

module.exports = {
  content: ['../templates/**/*.html', '../accounts/templates/**/*.html', '../details/templates/**/*.html', '../proposals/templates/**/*.html', '../static/js/*.js', '../accounts/forms.py', '../proposals/*forms.py'],
  // The thrust-card accent is chosen in the admin and stored in a database row,
  // so no content scan can ever see the class it resolves to. These are the
  // seven `details.models.HomeThrust.COLOR_CHOICES` offers; keep the two lists
  // together, or a card renders with no accent at all.
  safelist: ['text-brand', 'text-ok', 'text-info', 'text-warn', 'text-err', 'text-maroon', 'text-muted'],
  theme: { extend: {
    colors: {
      // --- the neutral ramp, in the brand's own hue ---
      paper: tok('paper'),
      // Surfaces step up from the paper: a raised panel, a filled field, a well.
      surface: { DEFAULT: tok('surface-1'), 1: tok('surface-1'), 2: tok('surface-2'), 3: tok('surface-3') },
      // Lines step up by how hard they have to hold an edge. `field` is the one
      // a visitor uses to find an input, so it is the one held to 3:1.
      line: { DEFAULT: tok('line'), soft: tok('line-soft'), strong: tok('line-strong'), field: tok('line-field') },
      // Text steps down by how much it has to say.
      ink: { DEFAULT: tok('ink'), inverse: tok('ink-inverse') },
      heading: tok('heading'),
      body: { DEFAULT: tok('body'), strong: tok('body-strong') },
      muted: tok('muted'),
      subtle: tok('subtle'),

      // --- brand ---
      // Raised and pressed are mixed from the live brand, so they have no RGB
      // triplet of their own and no alpha modifier. Nothing needs one: a hover
      // state is a solid colour.
      brand: { DEFAULT: tok('brand'), raised: 'var(--nx-brand-raised)', pressed: 'var(--nx-brand-pressed)' },
      maroon: tok('maroon'),
      cream: tok('cream'),
      gold: tok('gold'),

      // --- status: a meaning, not a hue ---
      ok: { DEFAULT: tok('ok'), deep: tok('ok-deep'), wash: tok('ok-wash'), line: tok('ok-line') },
      err: { DEFAULT: tok('err'), deep: tok('err-deep'), wash: tok('err-wash'), line: tok('err-line') },
      warn: { DEFAULT: tok('warn'), deep: tok('warn-deep'), wash: tok('warn-wash'), line: tok('warn-line') },
      info: { DEFAULT: tok('info'), wash: tok('info-wash'), line: tok('info-line') },

      // The names the templates used before the tokens existed. They still
      // resolve, so nothing breaks mid-migration; they point at the brand.
      primary: 'rgb(var(--nx-brand-rgb) / <alpha-value>)',
      secondary: 'rgb(var(--nx-maroon-rgb) / <alpha-value>)',
      accent: 'rgb(var(--nx-cream-rgb) / <alpha-value>)',
      forest: 'rgb(var(--nx-brand-rgb) / <alpha-value>)',
    },
    fontFamily: { sans: font, serif: font, mono: font },
    boxShadow: { nexus: '0 16px 40px rgb(var(--nx-ink-rgb) / .08)' },
  } },
};
