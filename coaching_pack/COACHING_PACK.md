---
name: touch-ref-coaching-pack
description: Build a touch rugby referee coaching pack PDF, sized and margined for a specific coach's device, for one coach's tournament day -- a cover page, a pitch/time schedule, a de-duplicated referee index, a touch pitch diagram page, a breakpoint sheet for every game, CAS assessment sheets for any referee due an upgrade, a blank rankings page, and a spare blank breakpoint sheet -- from a coach's column of a tournament schedule spreadsheet. Defaults to reMarkable Paper Pure; pass --device for a coach on a different device (see "Known coach devices" in this file). Trigger when the user asks to build/regenerate a "coaching pack", "breakpoint sheet pack", "CAS sheet pack", or day-of-tournament coaching PDF, or mentions a coach's column/allocations from a touch referee tournament schedule together with "breakpoint sheet" and/or "CAS sheet". Do NOT use for standalone device page templates (blank installable Breakpoint Sheet / CAS templates) -- that's touch-ref-cas-bps-templates.
---

# Touch Ref Coaching Pack

Generates one PDF per coach per tournament day: a cover page, a pitch/time
schedule, a de-duplicated referee index, a touch pitch diagram page, a
breakpoint sheet for every game, CAS (Competency Assessment Sheet) pages
for any referee due an upgrade assessment, a blank rankings page, and a
spare blank breakpoint sheet -- sized and margined for whichever coach's
device the pack targets (see "Known coach devices" below), with an
Index/Rankings nav button on every page so the coach is never more than
one tap from either, plus a "Pitch" nav button on every breakpoint sheet
and CAS sheet (including the spare) linking to the pitch diagram page.

This skill was built for one specific coach ("Gray") on the reMarkable
Paper Pure, then extended to a second coach ("Avery") on an iPad. The
layout, colour scheme, ordering and behaviour below are the coach's
confirmed preferences -- keep them unless the user explicitly asks to
change something. Page *size* is the one thing that's meant to vary by
coach -- see "Known coach devices".

## Known coach devices

Each coach reads their pack on their own device -- pass the matching
`--device` value to `build_pack.py`. Recognize the coach's name (however
the user phrases it -- "make Avery's pack", "Avery's schedule", "for the director's
device") and use their device automatically; don't ask, and don't default
everyone to the reMarkable.

| Coach | Device | `--device` value |
|-------|--------|-------------------|
| Gray | reMarkable Paper Pure | `remarkable-pure` (default) |
| Avery | iPad Pro 11-inch (M4) | `ipad-pro-11-m4` |

If a new coach's device comes up, add a row here and a matching entry in
`DEVICE_PROFILES` in `build_pack.py` (see "Adding a new device" under
Extending this skill) rather than asking the user to repeat their device's
specs on every future run.

**This skill only produces the per-day coaching PDF.** It does not
generate standalone/installable device page templates -- that's a
separate skill, `touch-ref-cas-bps-templates`, which (along with this
skill) builds on the generic sizing logic in `remarkable-pure-template`
for the reMarkable specifically (that shared module is reMarkable-only;
other devices' geometry lives in this skill's own `DEVICE_PROFILES`, not
in the vendored module -- see "Adding a new device").
The three were previously one combined skill and were split apart because
generating a day's pack and generating device templates are different
jobs with different triggers, even though they share the same source
forms and page geometry.

## What you need before running this -- ASK, don't assume

Three inputs are required and must never be silently defaulted or
invented. If any is missing or unclear from the conversation, **stop and
ask the user** (use the AskUserQuestion tool if available; otherwise ask
in plain text) before generating anything:

1. **Tournament name**, for the cover page. If it isn't a clear, explicit
   input in the conversation, ask for it. Don't guess a name, and don't
   quietly fall back to a placeholder without asking first -- only use a
   placeholder like `"TOURNAMENT NAME TBC"` if the user explicitly says
   they don't have it yet and want to fill it in later.
2. **The allocations** -- the coach's schedule column for the day being
   built (which pitch/time/game/referees they're assigned to). If this
   hasn't been given (pasted spreadsheet text or a file), ask for it. Each
   time slot has 4 lines: the game line (`PITCH - CATEGORY   TeamA -
   TeamB`) followed by exactly 3 referee lines (`LEVEL - SURNAME, First`).
   Blank cells mean that coach has no game in that slot -- skip it.
3. **Day** for the cover page -- e.g. `"Day 1"` (matches the sheet's
   column header), or an actual calendar date/day-of-week if the user
   gives one. Shown on the cover directly under the tournament name. Ask
   for it if it isn't already clear from the conversation -- don't assume
   "Day 1" by default just because that's a common column header.

Also collect, asking if not given:

4. **Coach name** to prefill on every breakpoint sheet and CAS sheet --
   and to look up their device in "Known coach devices" above. If the
   coach isn't in that table yet and the user hasn't stated their device
   either, ask for the device (or fall back to `remarkable-pure`,
   confirming that assumption with the user rather than silently guessing
   for an unknown coach).

Do not ask about page size, orientation, toolbar margin, colour scheme, or
document ordering -- those are fixed below from prior sign-off (per
device, for page size/margin -- see "Known coach devices"). Only ask if
the user explicitly wants to change one of them for this run.

## Step 1 -- Parse the schedule into `games.json`

For each time slot the coach has a game, build one entry:

```json
{
  "time": "10:00", "pitch": "3", "category": "M30 Pool",
  "title": "WS Wildcats - NW Touch",
  "refs": [
    {"level": "2S*", "name": "HOLLOWAY, Ewan"},
    {"level": "5",   "name": "LANGDALE, Dev"},
    {"level": "3",   "name": "VOWLES, Idris"}
  ]
}
```

- The game line's leading number is the **pitch**, not a game ID.
- `category` and `title` split at the first run of whitespace after the
  pitch number (category is short, e.g. `M30 Pool`, `XO Pool`; title is
  `TeamA - TeamB`, occasionally with `(F)` for a friendly).
- Each referee line is `LEVEL - NAME`. Keep the level token exactly as
  written (e.g. `2S*`, `5S`, `2*`, `3`, `SA2*`, `NZ4`) -- the build script
  parses it:
  - the base level is the first run of digits **anywhere** in the code,
    not just a leading run -- most codes are digit-first with an optional
    trailing cosmetic letter (`2S`, `3S`, `5S`, ignore the letter for
    upgrade logic), but federation-badge codes put a letter prefix
    *before* the digit instead (`SA2` = a South-Africa-badged Level 2,
    `NZ4` = a New Zealand-badged Level 4 -- same idea, prefix instead of
    suffix, base level is still the digit)
  - a trailing `*` means the referee is **upgradable**, and needs a CAS
    sheet for **base level + 1**, regardless of which style the code is --
    a `2*` ref, a `2S*` ref, and a `SA2*` ref all need an L3 CAS sheet, the
    letter (prefix or suffix) never changes the target level
  - you don't need to do anything differently for federation-badge codes
    when writing `games.json` -- keep the level token exactly as given,
    the script handles the distinction on its own
- Referees who appear more than once in the day keep appearing once per
  game in `games.json` -- the build script de-duplicates them in the
  index itself, you don't need to do anything special.

Write this list to a `games.json` file (see `examples/day1_gray_games.json`
and `examples/day1_avery_games.json` in this skill for complete worked
examples from the coaches' own data).

### Half-game (split) slots, from a coaching-allocation + full-schedule pair

Some tournaments hand over the day's schedule as **two separate
documents** instead of one coach-per-column sheet -- recognize this shape
and cross-reference rather than asking the user to reformat it:

1. A **coaching allocation grid**: coach columns, time rows, each cell
   showing which pitch(es) that coach is on that slot as `P<n> <pool>`
   (e.g. `P4 M20`), or an em dash for no game. Cells with **two** pitches
   joined by `+` (usually highlighted) are **split slots**.
2. A **full pitch-by-time schedule**: pitch columns (not coach columns),
   time rows, each cell the game (category + teams) followed by the usual
   3 referee lines -- same 4-line-per-slot shape as the coach-column
   format, just indexed by pitch instead of by coach.

For each time slot in the coach's allocation row: look up `P<n>` against
the full schedule at that `(pitch, time)` to get category/title/refs, same
as parsing a normal coach-column cell. A blank cell or em dash still means
no game -- skip it, as before.

**Split slots** mean the coach covers half a game on each of two pitches
-- output **two separate `games.json` entries** at that time, one per
pitch, each with the full game/refs for *that* pitch, and `"time"` set to
`"<HH:MM> H1"` for the first-listed pitch and `"<HH:MM> H2"` for the
second (e.g. `"08:30 H1"` / `"08:30 H2"`) -- order follows the order the
two pitches are listed in the allocation cell, not pitch number. Every
other field on an H1/H2 entry is independent -- it's simply two ordinary
`games.json` entries that happen to share a clock time, not a special
object shape. This means separate breakpoint sheets, one per half, which
matches how the coach actually experiences it (two different games, back
to back, half each).

Sanity-check while cross-referencing: the pool code in the allocation
cell (e.g. `M20`) should match the category in the schedule entry for
that `(pitch, time)` (e.g. `M20 Pool`) once you strip the ` Pool` suffix.
If they don't match, stop and recheck rather than guessing -- it usually
means a pitch or time got mis-copied.

## Step 2 -- Run the build script

```
python3 <skill_dir>/scripts/build_pack.py \
  --data games.json \
  --tournament "<tournament name>" \
  --day "<day label>" \
  --coach "<coach name>" \
  --device <device from "Known coach devices", omit for the default reMarkable> \
  --out <Output_File_Name>.pdf
```

The script needs `pymupdf` (`pip install pymupdf --break-system-packages`
if not already available). It reads its template assets
(`breakpoint_sheet.pdf`, `competency_sheets.pdf`,
`touch_europe_referee_logo.png`) from `<skill_dir>/assets/` by default --
pass `--assets-dir` only if you've relocated them. `--device` selects page
size/margins from `DEVICE_PROFILES` in the script (defaults to
`remarkable-pure`) -- see "Known coach devices" above for which coach uses
which, and "Adding a new device" under Extending this skill before adding
one. For the default device, it also imports `scripts/remarkable_pure.py`,
a vendored copy of the shared Paper Pure geometry module -- see that
file's docstring and the "Fixed layout decisions" section below before
touching reMarkable page size or margins specifically.

## Step 3 -- Verify before sending

Always sanity-check the output before delivering it:

```python
import fitz
doc = fitz.open("<Output_File_Name>.pdf")
# every link should resolve inside the document
for i in range(doc.page_count):
    for l in doc[i].get_links():
        assert 0 <= l.get("page", -1) < doc.page_count
```

Also diff extracted text against the source data -- every referee name
from `games.json` should appear somewhere in the combined extracted text,
and the day/tournament labels should appear on the cover. This has caught
real bugs that a visual render alone missed (see Gotchas).

Render at least the title page and one breakpoint sheet to PNG
(`page.get_pixmap(matrix=fitz.Matrix(2,2)).save(...)`) and look at them
too -- this has caught silent text-placement bugs before (see Gotchas
below).

Then deliver the PDF with SendUserFile.

## Fixed layout decisions (do not change without asking)

- **Page size**: per-device, via `--device` (see "Known coach devices").
  Default is Gray's reMarkable Paper Pure portrait canvas, 1404x1872 px @
  226 ppi -> ~447.15x596.19 pt, geometry sourced from
  `scripts/remarkable_pure.py` (vendored from the `remarkable-pure-template`
  skill) rather than defined independently -- see that skill if the
  reMarkable's own numbers ever need to change, and update all vendored
  copies together. Other devices (e.g. Avery's iPad) are defined directly in
  this skill's own `DEVICE_PROFILES` dict in `build_pack.py`, not vendored,
  since they're specific to this one skill -- see "Adding a new device"
  under Extending this skill.
- **Toolbar-safe margin**: per-device (`DEVICE_PROFILES`). The reMarkable
  is asymmetric -- ~130px (~0.575in) reserved on the **left** edge (where
  its own reading/annotation toolbar overlays), ~80px (~0.354in) on top,
  ~50px (~0.221in) on the right/bottom. Devices with no fixed-position
  toolbar overlaying page content (e.g. Avery's iPad -- ordinary PDF/
  annotation apps don't overlay the page canvas the way the reMarkable's
  own app does) use equal margins on all 4 sides instead; see
  `DEVICE_PROFILES` for exact numbers per device.
- **Colour**: navy/gold/grey only. **No red, ever**, and **no bold for
  upgradable referees either** -- the `*` already in their level code
  (e.g. `2S*`) is the only upgrade marker, everywhere (referee index,
  breakpoint sheet). Don't add colour or weight to call it out further.
- **Document order**: cover page -> schedule -> referee index -> **touch
  pitch diagram page** -> **breakpoint sheets grouped together**
  (chronological) -> **CAS sheets grouped together** (chronological) ->
  rankings page (blank) -> **a spare blank breakpoint sheet, at the very
  end** (fully blank, no fields prefilled -- for an unplanned/extra game).
  There is no separate "games index" page -- the schedule page and the
  referee index both link straight to breakpoint sheets, so a dedicated
  games index was redundant and was removed on request.
- **Nav bar on every page**: top-right corner has two small link buttons,
  "Index" (-> the referee index) and "Rankings" (-> the rankings page), on
  every single page including the cover -- so the coach can always jump to
  either in one tap. Pages that also have a specific contextual back-link
  (a breakpoint sheet's "< Schedule", a CAS sheet's "< This game's sheet")
  show it top-left, on the same row. Implemented once via the `nav_bar()`
  helper, wrapped by two callers: `page_header()` adds a title+subtitle
  below it (used by every page type except CAS sheets and the cover, which
  builds its own layout), and `nav_only_header()` is just the nav row plus
  a divider line, no title (CAS sheets only -- see "CAS sheet header"
  below). Adding a new page type? Call whichever of the two fits, so it
  inherits the nav buttons automatically.
- **"Pitch" nav button**: every breakpoint sheet (including the spare
  blank one) and every CAS sheet also gets a third nav button, "Pitch" ->
  the touch pitch diagram page, passed as `extra=[("Pitch", "pitch")]` to
  whichever header helper that page type uses (`page_header()` for
  breakpoint sheets, `nav_only_header()` for CAS sheets -- see "CAS sheet
  header" below). This is deliberately scoped to just those page types
  (per the coach's request), not added to the global Index/Rankings bar on
  every page -- `nav_bar()`'s `extra` param exists specifically so a page
  type can add its own buttons without changing the ones everyone else
  gets. If the coach later wants Pitch reachable from every page, add
  `("Pitch", "pitch")` to the `buttons` list inside `nav_bar()` itself
  instead of passing `extra=` everywhere.
- **Touch pitch page**: one reference page, `assets/touch_pitch.png`
  (source file provided by the coach; currently 659x930px -- swapped in to
  replace an earlier 189x267px version that was visibly soft on-device.
  Fit to the content box at native aspect ratio rather than stretched to
  full width, see `build_pitch_page()`). If the coach supplies a further
  improved or vector version later, drop it in as `assets/touch_pitch.png`
  (same filename) and it'll be picked up automatically -- no code change
  needed unless the aspect ratio changes a lot.
- **Referee index**: one row per referee for the whole day, no matter how
  many games they appear in. Each game appearance is its own small link
  chip (`[10:00]`, `[14:10]`, ...), left-aligned starting right after the
  name column, wrapping to further lines if needed. A **CAS-eligible**
  referee's `[L{n} CAS]` chip is **right-aligned** to the content edge on
  the row's first line, separate from the wrapping game-time chips (space
  for it is reserved so the two never collide). Never split one referee
  across multiple rows. "CAS-eligible" is not quite the same as
  "upgradable" -- see the `cas_eligible` Gotcha below before assuming
  every `*`-marked referee gets a chip.
- **Breakpoint sheet**: a CAS-eligible referee's name in the referee-name
  cell is itself a hyperlink to their CAS sheet, in addition to the
  "Upgradable this game: ..." footer note (which also links).
- **CAS sheet fields prefilled**: Referee Name, Assessment Location/Event
  (the **tournament name**, e.g. `"EYTC '26"` -- see "CAS sheet fields
  differ by level" below), Game Division, and -- **Levels 3-5 only** -- Day,
  Time, Field. **Left blank**: Referee NTA & Club, Game Standard (no
  reliable source for these from the spreadsheet -- the coach fills them
  by hand).
- **CAS sheet fields differ by level**: the official form isn't one layout
  reused 5 times -- Levels 1-2 have no Day/Time/Field row at all (just
  "Referee Name:" / "Referee NTA & Club:" then "Assessment Location/Event:"
  / "Game Division:" / "Game Standard:"); Levels 3-5 combine name+NTA into
  one field and add a dedicated Day/Time/Field row. `build_cas_page()`
  looks up `CAS_FIELDS_BY_LEVEL[level]` (5 separate, precisely-measured
  coordinate sets, not one shared dict) and only places Day/Time/Field when
  `has_time_row` is true for that level. See SKILL.md Gotchas ("CAS L1/L2
  header layout") before assuming levels share geometry.
- **CAS sheet header**: nav row only (`nav_only_header()`), no title or
  subtitle -- the embedded form already prints its own "REFEREE BADGE
  COMPETENCY ASSESSMENT SHEET LEVEL N" title plus the filled Referee
  Name/Day/Time/Field/Division fields right below, so a separate
  "CAS - Level N · Name" / "Currently ... · Pitch ... · Time ..." header
  was pure duplication (coach feedback) and was removed. Breakpoint sheets
  keep their full `page_header()` (title + subtitle) -- only CAS sheets
  had this specific duplication, since only CAS embeds a form with its own
  prominent title. Don't extend this to other page types without asking.
- Original templates (`assets/breakpoint_sheet.pdf`,
  `assets/competency_sheets.pdf`) are **embedded and scaled**, not
  redrawn -- this preserves the official CAS form wording exactly rather
  than risking a transcription error, and keeps the breakpoint sheet's
  original formatting/colours. Don't switch to redrawing the tables from
  scratch.

## Gotchas (learned the hard way -- read before editing the script)

- **`page.insert_textbox()` silently drops text** (no exception) when it
  doesn't fit the box -- either because the box is too short for the
  requested font size's line height, **or because the text is too wide
  and would need to wrap to a second line that doesn't fit**, **or
  because a page-geometry change shrank the available space** (this
  skill's cover-page "Day 1" label fit fine at the old, wrong Paper Pro
  page size and silently vanished once the page was corrected to the
  smaller Paper Pure size -- caught by text-extraction diff, not by
  looking at a render). This has now caused **six** separate real bugs
  (the Coach/Date row, the CAS Day/Time/Field row, the referee-index name
  column, the nav bar, and the cover page's Day label -- all
  height-triggered -- and the breakpoint sheet's referee-name cells --
  width-triggered, e.g. `"VENNING, Nia  (4S)"` and `"OVERTON, Eben
  (2S*)"` were both silently dropped because they exceeded the ~86pt
  column width at the old page size). Every one was only caught by
  rendering and eyeballing the output, or by diffing extracted PDF text
  against the source data -- never by an exception. Treat this as the
  default failure mode any time new text is added to a tight row/column,
  *and* any time the page geometry changes even if no text changed. For
  short single-line labels, always use
  `page.insert_text(point, text, fontsize, fontname, color)`
  (baseline-anchored) instead -- it's reliable. When the text's length is
  unpredictable (referee names, etc.), also measure it with
  `fitz.get_text_length(text, fontname, fontsize)` against the available
  column width and shrink the font size proportionally
  (`size = max(5.5, size * avail_w / w)`) if it's too wide, so it still
  fits on one line rather than wrapping or vanishing. `build_breakpoint_page`'s
  and `build_cas_page`'s `place()` helpers do this now -- copy that
  pattern for any new variable-length text. Only use `insert_textbox` for
  text that actually needs wrapping, and give it generous height.
- PyMuPDF's base-14 fonts (`helv`, `hebo`) have **no glyphs for em dash
  (--), arrows (-> <-), or emoji** -- they silently render as `?`. Use
  plain ASCII (`-`, `<`, `>`) instead. The middot `.` does render fine.
- Always re-render and look at the actual PDF pages after any change, and
  also diff extracted text against expected content -- several of the
  above bugs produced no error, just missing text that a quick visual
  glance can still miss (the cover-page bug was subtle enough that it
  took a text-extraction check, not a screenshot, to catch it).
- **CAS sheet overflow**: `build_cas_page()` used to scale `CAS_CROP` to
  fit `CONTENT_W` only, never checking the resulting height against the
  page's remaining vertical space -- it silently ran past the bottom
  margin on every level. Worse, the single fixed `CAS_CROP` rect (tuned by
  eyeballing the Level 3 page) doesn't fit all 5 level forms equally: the
  official templates aren't laid out identically page to page (Level 2's
  table has far more rows than Level 3's, same page size), so that crop
  cut off Level 2's entire "Coaching Feedback" box outright and sliced
  mid-line through Level 5's assessor-signature text. Fixed by (a)
  widening `CAS_CROP`'s bottom to 797pt, measured via `get_text()` /
  `get_drawings()` on all 5 pages so the coaching-feedback box and
  signature line are fully included on every level, and (b) scaling by
  `min(avail_w/crop.width, avail_h/crop.height)` (fit-to-box, same pattern
  as `build_pitch_page()`) instead of width alone. If the source
  `competency_sheets.pdf` is ever replaced, re-measure both before
  assuming the existing crop still fits.
- **CAS filled text looked messy**: the source form's "blank line" fields
  (Referee Name, Day, Time, Field, Division) are a row of printed dots
  sitting at roughly the same baseline our inserted text uses -- not a
  separate underline beneath it. Drawing straight over them let the dots
  show through the letters like a strikethrough. Fixed by painting a white
  `page.draw_rect(..., fill=(1,1,1))` over each field's transformed box
  immediately before `insert_text` in `build_cas_page`'s `place()` -- copy
  this pattern for any new field placed on top of a dotted/underlined
  template field, not just baseline-anchored `insert_text` on its own.
- **Referee index overflow**: `build_referees_index()` used to draw every
  referee onto one fixed page with no bounds check -- a day with enough
  referees (24 in the coach's own EYTC data) simply ran text off the
  bottom of the page. Fixed by simulating each row's chip-wrap height
  *before* drawing it, and starting a new "Index - Referees (cont.)" page
  (via `nav_bar()`+`page_header()`, no special bookmark -- only the first
  page needs one, since that's the only page the "Index" nav button ever
  targets) whenever the next row wouldn't fit. Any future page type that
  draws a variable-length list should use this same
  measure-before-you-draw pattern rather than trusting content to fit one
  page.
- **CAS sheet header was pure duplication**: CAS sheets used to get the
  same `page_header()` (title + subtitle) as every other page type --
  e.g. "CAS - Level 3 · KELMSCOTT, Alba" / "Currently 2* · Pitch 3 · 12:40
  · M20 Pool". But the embedded form directly below it already prints its
  own "REFEREE BADGE COMPETENCY ASSESSMENT SHEET LEVEL 3" title plus the
  filled Referee Name/Day/Time/Field/Division fields -- so the custom
  title+subtitle repeated everything the form itself already showed, for
  no benefit (coach feedback). Fixed by giving CAS sheets `nav_only_header()`
  instead of `page_header()` -- nav row + divider, no title/subtitle. This
  also freed ~40pt of vertical room, which raised the CAS fit-to-box scale
  (bigger, more legible embedded form) as a side effect. This was scoped
  to CAS sheets only, on explicit request -- breakpoint sheets keep their
  full header and should not be changed to match without being asked,
  since their title (pitch/time/day) isn't repeated inside the embedded
  breakpoint form the same way.
- **CAS L1/L2 header layout**: assumed, without checking, that all 5 CAS
  level pages shared one field layout -- copied from Level 3 -- and used a
  single `CAS_FIELDS` dict for all of them. They don't: Levels 1-2 have a
  visibly different header (no Day/Time/Field row; separate "Referee
  Name:" and "Referee NTA & Club:" fields instead of one combined field),
  which put Day/Time/Field text in the wrong place on real Level 2 CAS
  pages (coach feedback). `CAS_FIELDS_BY_LEVEL` now holds 5 separately
  measured coordinate sets with a `has_time_row` flag per level, and
  `build_cas_page()` only places Day/Time/Field where that flag is true.
  Coordinates for every field on every level were measured directly via
  `page.get_text("rawdict")` character bounding boxes (not the coarser
  `"words"` extraction -- on Levels 4-5 the trailing dots run right into
  the next label with no space between them, e.g.
  `"...................Assessment"`, so `"words"` merges them into one
  token and hides the true field boundary; char-level bboxes don't have
  that problem). If the source `competency_sheets.pdf` is ever replaced,
  re-run that measurement for all 5 pages -- don't assume they still match,
  even to each other.
- **CAS "Assessment Location/Event" now carries the tournament name**: was
  previously left blank as "no reliable source" -- but the tournament name
  passed to `--tournament` *is* the event, so it's now placed there for
  every level (`place("location", self.tournament_name)`), e.g. `"EYTC
  '26"`. The physical location itself is still unknown and left blank
  within that same combined field. "Game Standard" is still genuinely
  unknown and stays blank.
- **Page geometry used to be module-level constants, now it's per-instance**:
  `PAGE_W`, `PAGE_H`, `CONTENT_X0/X1/Y0/Y1`, `CONTENT_W/H` used to be
  computed once at import time from the (reMarkable-only) vendored module
  and referenced as bare names throughout the class. Adding a second device
  (Avery's iPad) meant these can no longer be fixed at import time -- they're
  now computed in `PackBuilder.__init__` from `DEVICE_PROFILES[device]` and
  stored as `self.PAGE_W` etc.; every method reads them off `self`. If you
  add a new page-building method, use `self.CONTENT_X0` etc., not a bare
  module-level name -- there isn't one anymore, and a bare reference will
  raise `NameError` immediately (loudly, not silently -- but still confirm
  with a syntax/import check after editing). `BP_CROP`, `CAS_CROP`,
  `CAS_FIELDS_BY_LEVEL`, and the fonts/colours stayed module-level
  constants on purpose -- they describe the fixed source template PDFs, not
  the output page, so they're the same for every device.
- **Half-game time labels ("08:30 H1") were on a silent-drop cliff**: the
  schedule table's Time column (`build_front_summary`) placed `g["time"]`
  with plain `insert_textbox` at a fixed width, sized for "HH:MM" (5
  chars). It happened to still fit "HH:MM H1" (8 chars) -- but only by
  ~6pt, on the exact failure mode (`insert_textbox` silently drops
  overflowing text, no exception) already responsible for six other bugs
  in this file. Fixed proactively, before it broke on some longer future
  label, by switching that cell to measure + shrink-to-fit via
  `insert_text`, the same pattern used for referee names. The breakpoint
  sheet's own "TimeSlot" field and the page title both had enough margin
  (>25pt spare) to leave alone -- measured with `fitz.get_text_length`
  before deciding, not assumed.
- **`base_level` parsing only looked at the start of the code, so
  federation-badge levels like `SA2*` got no CAS sheet at all**: `2S*` and
  `SA2*` both mean "a Level 2 referee, upgradable" -- the `S` and `SA` are
  just different styles of badge annotation (cosmetic suffix vs.
  federation-of-origin prefix), and both should resolve to an L3 CAS
  sheet. The original digit-extraction only scanned from the front of the
  string and stopped at the first non-digit, so `2S` correctly found `2`
  (digit first), but `SA2` found nothing (letter first) and came back
  `base_level=None` -- silently treating a real upgradable referee as
  having no CAS target. **This produced no error and no obviously-wrong
  output** -- the referee just quietly got no CAS chip/link, on a coaching
  pack a human wouldn't cross-check row by row against the source roster.
  Fixed by searching for the first run of digits *anywhere* in the code
  (`re.search(r"\d+", core)`) instead of only a leading run -- correctly
  handles both suffix-style (`2S`, `3S`, `5S`) and prefix-style (`SA2`,
  `NZ4`) codes now. If another federation-prefix style shows up that this
  doesn't handle (e.g. two-letter level suffixes, or digits appearing more
  than once in one code), don't assume -- check `re.search` actually
  extracts the badge-holder's real level, not just *a* number in the
  string.
- **"upgradable" != "cas_eligible"**: the referee index, the breakpoint
  sheet's ref-name links, and its "Upgradable this game" footer note all
  used to gate on `r["upgradable"]` alone. That's true for any level code
  ending `*` -- including, before the fix above, ones `parse_ref` failed
  to extract a `base_level` from -- and for those, `next_level` was
  `None`, but the UI still built a chip/link/footer entry reading
  literally `"LNone CAS"`, with the link silently going nowhere
  (`resolve_links()` drops links to a bookmark that was never created --
  no error, just a dead tap target, exactly like the sibling
  `touch-ref-cas-bps-templates` skill's PNG transparency bug: a
  well-formed-looking artifact with no working content behind it). Now
  that `base_level` parsing is fixed above, every currently-known level
  style resolves to a real target -- but keep this gate anyway rather
  than reverting to a plain `upgradable` check, since a *genuinely*
  unparseable future code (no digits at all) would hit the exact same
  failure mode. `parse_ref` computes `cas_eligible = upgradable and
  next_level in CAS_LEVEL_PAGE`; all CAS-linked UI (plus the main
  CAS-page-building loop) keys off that, never off `upgradable` alone.

## Extending this skill

- **Adding a new device**: add an entry to `DEVICE_PROFILES` in
  `build_pack.py` (label, ppi, portrait px_w/px_h, and margins in px --
  `toolbar_margin_px` equal to `side_margin_px` unless the device's own
  reading app overlays a fixed toolbar on the page the way the reMarkable's
  does), then add a row to "Known coach devices" above with the coach who
  uses it. Confirm the device's actual native panel resolution and ppi
  (search, don't assume -- this skill already got the reMarkable's own
  device wrong once, and Apple's tech-specs pages list resolution
  landscape-first, easy to transpose by mistake) before adding it. All
  other geometry (`BP_CROP`, `CAS_CROP`, `CAS_FIELDS_BY_LEVEL`, fonts) is
  independent of device -- those describe the fixed source template PDFs,
  never the output page, and don't need touching.
- **Changing the reMarkable's own numbers**: unlike other devices, the
  `remarkable-pure` profile is sourced from `scripts/remarkable_pure.py`, a
  vendored copy of the `remarkable-pure-template` skill's canonical module,
  not defined directly in `DEVICE_PROFILES`. To change the reMarkable's
  device/orientation, update that module (in this skill's `scripts/`
  folder, and ideally in the source `remarkable-pure-template` skill and
  `touch-ref-cas-bps-templates`'s vendored copy too, to keep all three in
  sync) rather than overriding it in `DEVICE_PROFILES`.
- **Multiple coaches / the full spreadsheet**: run Step 1 + Step 2 once per
  coach per day, with that coach's `--device` (see "Known coach devices").
  Nothing in the script is Gray- or Day-1-specific; those are just the
  `--coach`/`--day`/`--data`/`--device` values used so far.
- **Direct Google Sheets input**: not wired up yet. For now this skill
  expects the schedule pasted as text or already turned into `games.json`
  by whoever invokes it.
- **Device page templates**: if the user wants standalone, installable
  Breakpoint Sheet / CAS templates for the reMarkable itself (not part of
  a generated pack), that's `touch-ref-cas-bps-templates`, not this
  skill.
