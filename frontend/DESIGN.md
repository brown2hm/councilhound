# CouncilHound design system

CouncilHound is a local civic publication built on the public record. The
interface should read like a careful newspaper with a good research desk:
quiet paper, forest-green type, fine rules, and colour only where it means
something. It is not a SaaS dashboard and not a chat app.

This file is the rulebook. The values live in [`lib/tokens.json`](lib/tokens.json),
which `tailwind.config.ts`, the map code and `npm run check:contrast` all
read. To change a colour, edit the JSON, run the check, then update the
tables below.

## Principles

1. **The record leads.** Dates, votes, statuses, sources and uncertainty
   are interface, not footnotes. Every claim that needs evidence links to it.
2. **Facts and synthesis stay apart.** What the city or a meeting said
   (official status, votes, filings) is set apart from what CouncilHound's AI
   wrote (wiki prose, summaries). The AI part is labelled every time.
3. **Rules, not boxes.** Group content with whitespace and fine dividers.
   Use a 2px ink rule under a section head. Avoid cards around content that
   already sits in a list.
4. **Colour carries meaning.** Status, body identity and the one brand
   accent. Never decoration, never the only signal (always pair with a word).
5. **Type does the hierarchy.** Newsreader for headlines, Inter for
   everything you read quickly or operate.
6. **One template per kind of page.** Briefing (editorial), explorer
   (research), record (detail). Don't mix their layouts.

## Colour

Tailwind class names match the token names (`bg-canvas`, `text-muted`,
`border-hairline`, `bg-forest` and so on).

### Surfaces and lines

| Token | Hex | Use |
|---|---|---|
| `canvas` | `#f7f6f0` | Page background ("paper"). Default everywhere. |
| `soft` | `#f0eee5` | Footer, quiet bands (Ask band), row hover. |
| `card` | `#e9e5d8` | Chips, code labels, neutral pills. |
| `strong` | `#ded7c6` | Neutral status tint, bar tracks, "away" segments. Never text. |
| `hairline` | `#ddd8cb` | Dividers, input borders. Never text. |
| `hairline-soft` | `#e8e4d9` | Inner dividers, hatching. Never text. |

### Text

| Token | Hex | Contrast on canvas | Use |
|---|---|---|---|
| `ink` | `#1c2a22` | 13.8:1 | Headlines, primary text, 2px section rules. |
| `body-strong` | `#24332b` | 12.3:1 | Emphasised running text. |
| `body` | `#3a4740` | 9.0:1 | Running text. |
| `muted` | `#4e5a52` | 6.7:1 | Meta lines, captions, secondary links. |
| `muted-soft` | `#5e6962` | 5.3:1 | Least important meta. Still AA on `canvas`, `soft` and `card`. |

### Brand

| Token | Hex | Use |
|---|---|---|
| `forest` | `#263d32` | The brand colour: primary buttons, active tab/view, bars, council body dot, focus rings. Text-safe (10.8:1). |
| `forest-deep` | `#1b2e25` | Hover/pressed state for `forest`. |
| `sage` | `#7a8f75` | Graphics only (3.2:1): underline decorations, approved map pins, mention rings. **Not text.** |
| `sage-light` | `#b8c8b0` | Text or fills on `forest` (6.6:1); light fills on canvas. |
| `ochre` | `#b57c49` | Highlight: quote rules, callout borders, Planning Commission dot, in-progress pins. Large text only (3.3:1). |
| `hound` | `#a04d2a` | The mascot's orange. Eyebrows on headlines, "Ask" nav accent, emphasis links. Text-safe (5.4:1). |

### Body identity dots

Council `forest`, Planning Commission `ochre`, School Board `plum` `#6a5a8c`,
Parks and Recreation (PRAB) `moss` `#557a45`, Housing (HHCAB) `sky` `#3f6f8f`.
Each is at least 3:1 on canvas. Always show the body's name somewhere nearby.

### Status

A tint background with matching text. Every pair is at least 6.7:1.

| Status | Background | Text |
|---|---|---|
| in progress, pending | `tint-ochre` `#f2e4cc` | `tint-ochre-text` `#6a4517` |
| proposed, pre-application | `tint-plum` `#e7e2ef` | `tint-plum-text` `#46395f` |
| approved, completed, yes vote | `tint-sage` `#dde6d8` | `tint-sage-text` `#24432f` |
| denied, failed, no vote, hearing | `tint-rust` `#f3ddd3` | `tint-rust-text` `#7a2f1b` |
| deferred, continued, withdrawn, unknown | `strong` | `body` |
| Callout (open questions) | `callout` `#f4edd9` + `ochre` border | `tint-ochre-text` |

Map pins use the same mapping through `lib/tokens.json` (see
`components/MapView.tsx`). Use `StatusBadge` and don't restyle it per page.
Its `outline` variant is for a "from" status next to a tinted "to".

### Contrast check

`npm run check:contrast` checks every pair listed under `contrast` in
`tokens.json`: body text needs 4.5:1, large text and graphics 3:1. When a new
foreground and background pairing appears in the UI, add it there.

## Typography

| Role | Face | Size / weight | Notes |
|---|---|---|---|
| Nameplate, page title | Newsreader | 34px (42px project title), 500, -0.4px | `font-display` |
| Lede headline | Newsreader | 26px mobile, 34px desktop, 500, leading 1.15 | `[text-wrap:balance]` |
| Section head | Newsreader | 24px, 500 | Sits on a 2px `ink` rule |
| Card or record title | Newsreader | 18px, 500 | Official project cards |
| Pull quote | Newsreader | 18px | 2px `ochre` left rule |
| Row title | Inter | 15px, 600 | Ledger and table rows |
| Running text | Inter | 15px, leading 1.65 | Wiki and long prose |
| UI and body | Inter | 13–14px | |
| Meta | Inter | 12–13px, `muted` | |
| Eyebrow | Inter | 11–12px, 600, uppercase, +1.2 to 1.5px tracking | `muted`, or `hound` above a headline |

Numbers in tables and tallies use `tabular-nums`. Don't use type smaller than
11px, and keep 11px for uppercase labels only.

## Spacing and layout

- 4px base unit. Common steps: 8, 12, 16, 20, 24, 32, 40px.
- Page gutters: 16px on mobile, 32px from `sm` up.
- Max widths: 1280px for explorers, 1180px for the briefing and record
  pages, 760–880px for running text.
- Space between sections: 40px (`gap-10`).
- Record pages use a two-column grid from `lg` up: content (max 760px) and a
  260px facts column (`CityRecord` on development pages) that sticks below
  the header.

## Shape

The radius scale is flatter than Tailwind's default and is overridden in
`tailwind.config.ts`:

| Class | Radius | Use |
|---|---|---|
| `rounded-sm` | 2px | Heatmap cells |
| `rounded` | 3px | |
| `rounded-md` | 4px | Images, small buttons |
| `rounded-lg` | 6px | Inputs inside bands |
| `rounded-xl` | 8px | Inputs, filter selects |
| `rounded-2xl` | 10px | Legacy panels (avoid in new work) |
| `rounded-3xl` | 14px | Legacy feature panels (avoid) |
| `rounded-full` | pill | Badges, chips, pills, toggles |

No drop shadows except on map pins, map tooltips and the change cards that
float over the home map (`.ch-float` in `globals.css`: 60% white for unselected cards and nearly solid for the open one, a light blur
and one soft shadow, from `lg` up only).

## Patterns

- **Section head:** Newsreader title on a `border-b-2 border-ink` rule, with
  small `muted` links on the right ("all activity", "feed"). See
  `SectionHead` in `app/page.tsx`.
- **Ledger row:** a `divide-y divide-hairline` list with no outer box.
  Title, then status, then a short reason, then body and date.
- **Lede:** a `hound` eyebrow, a Newsreader headline, an optional quote with
  an `ochre` rule, then a `muted` meta line with source links.
- **Tabs:** text tabs with a 2px `forest` underline for the active one, on a
  2px `ink` rule (`ProjectTabs`).
- **View switch:** a pill group where the active option is `bg-forest
  text-canvas` and carries `aria-current`.
- **Primary button:** `bg-forest text-canvas`, hover `bg-forest-deep`.
  Secondary: `border-hairline` on `canvas`, hover `border-forest`.
- **AI labelling:** `WikiTrustBadges` beside every AI-written section, plus a
  plain sentence saying the text was written by AI.
- **Facts column:** "From the city's record" uses a `dl` of
  uppercase labels and values, then the source and the date it was read.
- **Missing image:** a hatched `soft` plate that names the project type and
  says there is no photo. Never a blank grey box.
- **Focus:** inputs show `border-forest` plus `ring-2 ring-forest/20`. Never
  remove an outline without a replacement.

## Don't

- Don't add a hex value in a component. Add a token or use an existing one.
- Don't put `sage`, `strong` or `hairline` on text.
- Don't use emoji as icons in UI chrome (the old "🔥 Hot" became "Hot").
- Don't wrap list content in rounded cards. Use rules.
- Don't make Ask the loudest thing on a page. It's a research tool, not the
  front door.
- Don't use white text on light surfaces. After moving a block from dark to
  light, check its `hover:text-white` classes.

## Known gaps

- Only the briefing, the explorer (`/topics`) and development project pages
  are restyled to this system. Meetings, members, topic detail, map,
  election and ask still use the older card-heavy layouts. They pick up the
  new colours but not the new structure.
- There is no dark mode.
- The hound mark has its own palette (coral, gold, peach). It is
  illustration, and its colours are not UI tokens.
