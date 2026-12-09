#!/usr/bin/env python3
"""
Build a reMarkable-sized coaching pack PDF for a touch referee coach's day
at a tournament: title page, pitch/time summary, a de-duplicated referee
index, a touch pitch diagram page, CAS assessment sheets for upgradable
referees, a blank rankings page, and a breakpoint sheet per game (grouped
together at the back).

Usage:
    python3 build_pack.py --data games.json --tournament "European Touch Champs 2026" \
        --day "Day 1" --coach "Gray" --out Day1_Gray_Pack.pdf
    python3 build_pack.py --data games.json --tournament "European Touch Champs 2026" \
        --day "Day 1" --coach "Avery" --device ipad-pro-11-m4 --out Day1_Avery_Pack.pdf

games.json shape:
[
  {
    "time": "10:00", "pitch": "3", "category": "M30 Pool",
    "title": "WS Wildcats - NW Touch",
    "refs": [
      {"level": "2S*", "name": "HOLLOWAY, Ewan"},
      {"level": "5",   "name": "LANGDALE, Dev"},
      {"level": "3",   "name": "VOWLES, Idris"}
    ]
  },
  ...
]

Referee level tokens: leading digits = base level (1-5), optional letter
suffix (e.g. "S") is ignored for upgrade purposes, trailing "*" = the
referee is upgradable and needs a CAS sheet for (base level + 1).

Page size / layout defaults to the reMarkable Paper Pure portrait canvas
(1404x1872 px @ 226 ppi) with a left toolbar-safe margin -- Gray's device,
and the one this pack layout was originally designed for. Pass --device to
target a different coach's device (see DEVICE_PROFILES below and SKILL.md's
"Known coach devices" list) -- e.g. --device ipad-pro-11-m4 for Avery's iPad
Pro 11" (M4).
"""
import argparse
import json
import os
import re
import sys

import fitz  # PyMuPDF

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import remarkable_pure as rp  # noqa: E402 -- vendored copy, see that file's docstring

# ---------------------------------------------------------------------------
# Device geometry -- reMarkable Paper Pure is the default, and the device
# this whole pack layout was originally designed for (Gray's device). Other
# coaches may read on a different device -- add a profile below rather than
# hardcoding a second script; everything else (crop rects, fonts, per-field
# coordinates) is independent of device since those describe the *source*
# template PDFs, not the output page.
#
# `toolbar_margin_px` is an EXTRA reserved margin on the left edge only, for
# devices whose own reading/annotation app overlays a fixed toolbar there
# (true of the reMarkable's own app). A device with no such overlay should
# set it equal to `side_margin_px` so all 4 margins come out equal -- see
# "ipad-pro-11-m4" below.
# ---------------------------------------------------------------------------
DEVICE_PROFILES = {
    "remarkable-pure": {
        "label": "reMarkable Paper Pure",
        # Sourced from the vendored remarkable_pure.py (shared with the
        # remarkable-pure-template and touch-ref-cas-bps-templates skills)
        # rather than redefined here, so all three skills can't drift apart
        # the way this one did when the device turned out to be a Paper
        # Pure, not a Paper Pro.
        "ppi": rp.PPI, "px_w": rp.PX_W, "px_h": rp.PX_H,
        "toolbar_margin_px": 130, "top_margin_px": 80, "side_margin_px": 50,
    },
    "ipad-pro-11-m4": {
        "label": "iPad Pro 11-inch (M4)",
        # Avery's device. Apple's published Liquid Retina panel spec is
        # "2420-by-1668-pixel resolution at 264ppi" (landscape-first, per
        # Apple's tech-specs convention) -- portrait is 1668 wide x 2420
        # tall, which is what a portrait-oriented coaching pack needs.
        # No fixed-position toolbar overlays page content in iPad PDF/
        # annotation apps the way the reMarkable's own app does, so all 4
        # margins are equal (no left-side reservation).
        "ppi": 264, "px_w": 1668, "px_h": 2420,
        "toolbar_margin_px": 60, "top_margin_px": 60, "side_margin_px": 60,
    },
}
DEFAULT_DEVICE = "remarkable-pure"

NAVY = (0.06, 0.14, 0.28)
BLUE = (0.16, 0.33, 0.58)
LIGHT = (0.93, 0.95, 0.98)
GOLD = (0.72, 0.42, 0.06)
GREY = (0.45, 0.45, 0.45)

FONT = "helv"
FONT_B = "hebo"
# NOTE: PyMuPDF's base-14 fonts have no glyphs for em dash / arrows / emoji
# (they render as "?"). Stick to plain ASCII (-, <, >) and the middot (.),
# which does render.

CAS_LEVEL_PAGE = {1: 0, 2: 1, 3: 2, 4: 3, 5: 4}  # CAS PDF page index per level

# Geometry captured from the source templates via pdfplumber inspection.
BP_CROP = fitz.Rect(12, 48, 583, 580)          # breakpoint_sheet.pdf page 0
BP_ROW_COACH_DATE = (53.68, 67.10)
BP_ROW_CATEGORY_SLOT = (67.10, 80.75)
BP_ROW_REFNAMES = (80.75, 98.56)
BP_COLS = [17.65, 209.63, 332.08, 454.87, 577.61]  # 4 col boundaries -> 3 ref cols after label

CAS_CROP = fitz.Rect(20, 25, 578, 797)          # competency_sheets.pdf, per-level page
# Bottom was 750 -- too short. The 5 level pages don't share one layout: Level
# 2's table is much longer than Level 3's (same page size, denser rows), so a
# crop tuned by eyeballing Level 3 cut off Level 2's whole "Coaching Feedback"
# box, and sliced straight through Level 5's assessor-signature line. 797
# safely includes the coaching-feedback box AND the assessor signature line on
# every one of the 5 level pages (measured via get_text()/get_drawings() per
# page -- see SKILL.md Gotchas) so nothing is ever cut off. This makes the
# crop taller, which is exactly why build_cas_page() now scales to fit height
# as well as width -- see the Gotchas note on CAS overflow.
# The 5 level pages use two genuinely different header layouts, not one --
# Levels 1-2 have no Day/Time/Field row at all (just "Referee Name:" /
# "Referee NTA & Club:" then "Assessment Location/Event:" / "Game Division:"
# / "Game Standard:"); Levels 3-5 combine name+NTA into one field and add a
# dedicated "Day: / Time: / Field:" row. Using one shared coordinate set
# across all 5 (the old approach) put text in the wrong place on Levels 1-2,
# and was even slightly off between 3/4/5 (each level's table length shifts
# its header by a couple points). Every box below was measured per-level via
# `page.get_text("rawdict")` character positions -- see SKILL.md Gotchas
# ("CAS L1/L2 header layout") before changing these or swapping the source
# PDF. `has_time_row=False` levels simply have nowhere to put day/time/pitch
# -- those are only ever placed when True.
CAS_FIELDS_BY_LEVEL = {
    1: {  # unreachable in practice (next_level is always base+1, i.e. >=2)
        # -- kept accurate anyway so it's never a landmine if that changes.
        "has_time_row": False,
        "refname":  (154.4, 359.8, 72.0, 81.9),
        "location": (147.5, 330.3, 94.2, 104.1),
        "division": (391.0, 435.7, 94.2, 104.1),
    },
    2: {
        "has_time_row": False,
        "refname":  (151.4, 361.9, 66.4, 76.4),
        "location": (204.5, 354.7, 84.4, 94.4),
        "division": (415.3, 460.0, 84.4, 94.4),
    },
    3: {
        "has_time_row": True,
        "refname":  (178.9, 359.3, 58.9, 68.9),
        "location": (472.4, 545.0, 58.9, 68.9),
        "day":      (109.2, 153.9, 76.9, 86.9),
        "time":     (176.6, 223.8, 76.9, 86.9),
        "field":    (245.8, 280.4, 76.9, 86.9),
        "division": (341.1, 385.8, 76.9, 86.9),
    },
    4: {
        "has_time_row": True,
        "refname":  (178.9, 354.5, 58.9, 68.9),
        "location": (467.7, 560.4, 58.9, 68.9),
        "day":      (109.2, 153.9, 76.9, 86.9),
        "time":     (176.6, 223.8, 76.9, 86.9),
        "field":    (245.8, 280.4, 76.9, 86.9),
        "division": (341.1, 385.8, 76.9, 86.9),
    },
    5: {
        "has_time_row": True,
        "refname":  (187.2, 350.2, 60.4, 70.4),
        "location": (463.4, 558.6, 60.4, 70.4),
        "day":      (117.5, 166.6, 78.4, 88.4),
        "time":     (189.3, 236.5, 78.4, 88.4),
        "field":    (258.5, 293.2, 78.4, 88.4),
        "division": (353.8, 398.5, 78.4, 88.4),
    },
    # "standard" (Game Standard) deliberately omitted at every level -- no
    # reliable source for it from the spreadsheet, coach fills it by hand.
}


def parse_ref(level_raw, name):
    upgradable = level_raw.endswith("*")
    core = level_raw[:-1] if upgradable else level_raw
    # Base level is the first run of digits *anywhere* in the code, not
    # just a leading run -- most codes are digit-first with an optional
    # trailing cosmetic letter ("2S", "3S", "5S"), but federation-badge
    # codes put a letter prefix *before* the digit instead ("SA2" = a
    # South-Africa-badged Level 2 ref, "NZ4" = New Zealand-badged Level 4,
    # same idea as "2S" but prefix instead of suffix). A start-anchored
    # scan missed these entirely -- see SKILL.md Gotchas ("SA2* has no
    # CAS" -- it does, this was the bug).
    m = re.search(r"\d+", core)
    base_level = int(m.group()) if m else None
    next_level = base_level + 1 if (upgradable and base_level) else None
    return {
        "level_raw": level_raw,
        "base_level": base_level,
        "upgradable": upgradable,
        "next_level": next_level,
        # "upgradable" alone isn't enough to build/link a CAS page -- a
        # code with no digits at all anywhere (none seen yet, but possible)
        # would still come back with base_level/next_level None even after
        # the fix above. cas_eligible is the actual "can we send the coach
        # to a CAS page for this ref" check -- use this (not "upgradable")
        # for any CAS chip/link/footer-note UI. See SKILL.md Gotchas
        # ("upgradable != cas_eligible").
        "cas_eligible": upgradable and next_level in CAS_LEVEL_PAGE,
        "name": name,
    }


def load_games(data_path):
    with open(data_path) as f:
        raw = json.load(f)
    games = []
    for i, g in enumerate(raw):
        games.append({
            "id": g.get("id") or f"g{i + 1}",
            "time": g["time"],
            "pitch": str(g["pitch"]),
            "category": g["category"],
            "title": g["title"],
            "refs": [parse_ref(r["level"], r["name"]) for r in g["refs"]],
        })
    return games


class PackBuilder:
    def __init__(self, assets_dir, tournament_name, day_label, coach_name, device=DEFAULT_DEVICE):
        self.breakpoint_src = fitz.open(os.path.join(assets_dir, "breakpoint_sheet.pdf"))
        self.cas_src = fitz.open(os.path.join(assets_dir, "competency_sheets.pdf"))
        self.logo_path = os.path.join(assets_dir, "touch_europe_referee_logo.png")
        self.pitch_path = os.path.join(assets_dir, "touch_pitch.png")
        self.tournament_name = tournament_name
        self.day_label = day_label
        self.coach_name = coach_name

        if device not in DEVICE_PROFILES:
            raise ValueError(f"Unknown device {device!r}; known devices: {sorted(DEVICE_PROFILES)}")
        profile = DEVICE_PROFILES[device]
        self.device = device
        self.device_label = profile["label"]
        ppi = profile["ppi"]
        self.PAGE_W = profile["px_w"] / ppi * 72
        self.PAGE_H = profile["px_h"] / ppi * 72
        toolbar_margin = profile["toolbar_margin_px"] / ppi * 72
        top_margin = profile["top_margin_px"] / ppi * 72
        side_margin = profile["side_margin_px"] / ppi * 72
        self.CONTENT_X0 = toolbar_margin
        self.CONTENT_X1 = self.PAGE_W - side_margin
        self.CONTENT_Y0 = top_margin
        self.CONTENT_Y1 = self.PAGE_H - side_margin
        self.CONTENT_W = self.CONTENT_X1 - self.CONTENT_X0
        self.CONTENT_H = self.CONTENT_Y1 - self.CONTENT_Y0

        self.out = fitz.open()
        self.bookmarks = {}       # name -> (page_no, fitz.Point)
        self.pending_links = []   # (page_no, rect, target_name)

    # -- low level helpers ---------------------------------------------
    def new_page(self):
        return self.out.new_page(width=self.PAGE_W, height=self.PAGE_H)

    def mark(self, name, page_no, point=None):
        self.bookmarks[name] = (page_no, point or fitz.Point(self.CONTENT_X0, self.CONTENT_Y0))

    def link_to(self, page_no, rect, target_name):
        self.pending_links.append((page_no, rect, target_name))

    def resolve_links(self):
        for page_no, rect, target_name in self.pending_links:
            if target_name not in self.bookmarks:
                continue
            tgt_page, tgt_point = self.bookmarks[target_name]
            self.out[page_no].insert_link({
                "kind": fitz.LINK_GOTO, "from": rect,
                "page": tgt_page, "to": tgt_point, "zoom": 0,
            })

    def nav_bar(self, page, y0, back=None, extra=None):
        """Top nav row: optional contextual back-link on the left, and
        Index / Rankings quick-jump buttons on the right -- present on
        every page. `extra` is an optional list of (label, target) button
        tuples added further left of Rankings/Index, for page types that
        need an additional jump (e.g. breakpoint/CAS sheets link to
        "Pitch") without adding it to every page."""
        # NOTE: insert_text (baseline-anchored), not insert_textbox -- see
        # the Gotchas section in SKILL.md. insert_textbox silently drops
        # text when the box is shorter than the font's line height, which
        # this nav row reliably triggers.
        page_no = page.number
        nav_h = 13
        fs = 8
        baseline_y = y0 + nav_h - 3

        if back:
            back_label, back_target = back
            w = fitz.get_text_length(back_label, fontname=FONT, fontsize=fs) + 4
            page.insert_text(fitz.Point(self.CONTENT_X0, baseline_y), back_label,
                              fontsize=fs, fontname=FONT, color=BLUE)
            rect = fitz.Rect(self.CONTENT_X0, y0, self.CONTENT_X0 + w + 16, y0 + nav_h)
            self.link_to(page_no, rect, back_target)

        x = self.CONTENT_X1
        buttons = [("Rankings", "rankings"), ("Index", "index:referees")]
        if extra:
            buttons = buttons + list(extra)
        for label, target in buttons:
            w = fitz.get_text_length(label, fontname=FONT, fontsize=fs) + 10
            page.insert_text(fitz.Point(x - w + 5, baseline_y), label,
                              fontsize=fs, fontname=FONT, color=BLUE)
            rect = fitz.Rect(x - w, y0, x, y0 + nav_h)
            self.link_to(page_no, rect, target)
            x -= (w + 8)

        return y0 + nav_h + 6

    def page_header(self, page, title, subtitle=None, back=None, extra=None):
        y = self.nav_bar(page, self.CONTENT_Y0, back=back, extra=extra)
        page.insert_textbox(
            fitz.Rect(self.CONTENT_X0, y, self.CONTENT_X1, y + 26),
            title, fontsize=15, fontname=FONT_B, color=NAVY,
        )
        y += 24
        if subtitle:
            page.insert_textbox(
                fitz.Rect(self.CONTENT_X0, y, self.CONTENT_X1, y + 16),
                subtitle, fontsize=9, fontname=FONT, color=GREY,
            )
            y += 16
        page.draw_line(fitz.Point(self.CONTENT_X0, y + 4), fitz.Point(self.CONTENT_X1, y + 4),
                        color=NAVY, width=1)
        return y + 14

    def nav_only_header(self, page, back=None, extra=None):
        """Nav row + divider, no title/subtitle text -- for CAS sheets. The
        embedded form already prints its own big "REFEREE BADGE COMPETENCY
        ASSESSMENT SHEET LEVEL N" title plus filled Referee Name/Day/Time/
        Field/Division fields right below, so a second title+subtitle
        repeating the same level, name, pitch, time and category was pure
        duplication (coach feedback) -- dropped, not just hidden, so CAS
        pages get back the ~40pt of vertical room too (see
        `build_cas_page()` and SKILL.md Gotchas)."""
        y = self.nav_bar(page, self.CONTENT_Y0, back=back, extra=extra)
        page.draw_line(fitz.Point(self.CONTENT_X0, y + 4), fitz.Point(self.CONTENT_X1, y + 4),
                        color=NAVY, width=1)
        return y + 14

    @staticmethod
    def make_transform(crop, target_x0, target_y0, target_w):
        scale = target_w / crop.width
        def tx(sx, sy):
            return (target_x0 + (sx - crop.x0) * scale,
                    target_y0 + (sy - crop.y0) * scale)
        return tx, scale

    # -- pages ------------------------------------------------------------
    def build_title_page(self):
        page = self.new_page()
        page_no = page.number
        self.mark("title", page_no)

        page.draw_rect(fitz.Rect(0, 0, self.PAGE_W, 10), color=NAVY, fill=NAVY)
        page.draw_rect(fitz.Rect(0, 10, self.PAGE_W, 14), color=GOLD, fill=GOLD)
        page.draw_rect(fitz.Rect(0, self.PAGE_H - 14, self.PAGE_W, self.PAGE_H - 10), color=GOLD, fill=GOLD)
        page.draw_rect(fitz.Rect(0, self.PAGE_H - 10, self.PAGE_W, self.PAGE_H), color=NAVY, fill=NAVY)

        self.nav_bar(page, 22)

        logo_w = 240
        logo_h = logo_w * (202 / 332)
        logo_x0 = (self.PAGE_W - logo_w) / 2
        logo_y0 = self.CONTENT_Y0 + 60
        if os.path.exists(self.logo_path):
            try:
                page.insert_image(fitz.Rect(logo_x0, logo_y0, logo_x0 + logo_w, logo_y0 + logo_h),
                                   filename=self.logo_path, keep_proportion=True)
            except Exception:
                pass

        y = logo_y0 + logo_h + 50
        page.insert_textbox(fitz.Rect(self.CONTENT_X0, y, self.CONTENT_X1, y + 60),
                             self.tournament_name, fontsize=20, fontname=FONT_B, color=NAVY, align=1)
        y += 56
        page.draw_line(fitz.Point(self.PAGE_W / 2 - 60, y), fitz.Point(self.PAGE_W / 2 + 60, y), color=GOLD, width=2)
        y += 22
        # insert_textbox silently dropped this at 16pt in a 26pt-tall box on
        # the Paper Pure's tighter page geometry -- see SKILL.md Gotchas.
        # Baseline-anchored insert_text, centred manually, instead.
        day_fs = 16
        day_w = fitz.get_text_length(self.day_label, fontname=FONT, fontsize=day_fs)
        page.insert_text(fitz.Point((self.PAGE_W - day_w) / 2, y + 18), self.day_label,
                          fontsize=day_fs, fontname=FONT, color=NAVY)
        y += 34
        page.insert_textbox(fitz.Rect(self.CONTENT_X0, y, self.CONTENT_X1, y + 20),
                             f"Coach: {self.coach_name}", fontsize=11, fontname=FONT, color=GREY, align=1)

        footer_y = self.CONTENT_Y1 - 40
        page.insert_textbox(fitz.Rect(self.CONTENT_X0, footer_y, self.CONTENT_X1, footer_y + 30),
                             "Breakpoint sheets & CAS assessments", fontsize=9, fontname=FONT,
                             color=GREY, align=1)
        return page_no

    def build_front_summary(self, games):
        page = self.new_page()
        page_no = page.number
        self.mark("front", page_no)
        y = self.page_header(page, "Today's Schedule", "Pitch & time at a glance")

        col_time_w, col_pitch_w, row_h, header_h = 55, 55, 30, 20
        hx0, hx1 = self.CONTENT_X0, self.CONTENT_X1
        page.draw_rect(fitz.Rect(hx0, y, hx1, y + header_h), color=NAVY, fill=NAVY)
        page.insert_textbox(fitz.Rect(hx0 + 4, y + 3, hx0 + col_time_w, y + header_h - 2),
                             "Time", fontsize=9, fontname=FONT_B, color=(1, 1, 1))
        page.insert_textbox(fitz.Rect(hx0 + col_time_w, y + 3, hx0 + col_time_w + col_pitch_w, y + header_h - 2),
                             "Pitch", fontsize=9, fontname=FONT_B, color=(1, 1, 1))
        page.insert_textbox(fitz.Rect(hx0 + col_time_w + col_pitch_w + 4, y + 3, hx1 - 4, y + header_h - 2),
                             "Game", fontsize=9, fontname=FONT_B, color=(1, 1, 1))
        y += header_h

        for i, g in enumerate(games):
            band = LIGHT if i % 2 == 0 else (1, 1, 1)
            row_rect = fitz.Rect(hx0, y, hx1, y + row_h)
            page.draw_rect(row_rect, color=band, fill=band)
            page.draw_rect(row_rect, color=(0.8, 0.8, 0.8), width=0.5)
            # Time used to always be "HH:MM" (5 chars) and comfortably fit this
            # column via plain insert_textbox. Half-game slots ("HH:MM H1") are
            # longer and were only ~6pt inside the column's silent-drop cliff
            # (see SKILL.md Gotchas) -- switch to measure + shrink-to-fit, same
            # pattern as referee names, rather than trust a slim margin.
            time_text, time_size = g["time"], 10
            time_avail_w = col_time_w - 8
            w = fitz.get_text_length(time_text, fontname=FONT_B, fontsize=time_size)
            if w > time_avail_w:
                time_size = max(6.5, time_size * time_avail_w / w)
            page.insert_text(fitz.Point(hx0 + 4, y + row_h - 11), time_text,
                              fontsize=time_size, fontname=FONT_B, color=NAVY)
            page.insert_textbox(fitz.Rect(hx0 + col_time_w, y + 4, hx0 + col_time_w + col_pitch_w, y + row_h - 4),
                                 g["pitch"], fontsize=10, fontname=FONT_B, color=NAVY)
            page.insert_textbox(fitz.Rect(hx0 + col_time_w + col_pitch_w + 4, y + 4, hx1 - 4, y + row_h - 4),
                                 f"{g['category']}: {g['title']}", fontsize=9, fontname=FONT, color=NAVY)
            self.link_to(page_no, row_rect, f"game:{g['id']}")
            y += row_h

        note_rect = fitz.Rect(self.CONTENT_X0, y + 10, self.CONTENT_X1, y + 40)
        page.insert_textbox(note_rect, "Tap a row to jump to that game's breakpoint sheet.",
                             fontsize=8, fontname=FONT, color=GREY)
        return page_no

    def build_referees_index(self, games):
        seen = {}
        for g in games:
            for r in g["refs"]:
                seen.setdefault(r["name"], {"ref": r, "games": []})
                seen[r["name"]]["games"].append(g)

        name_col_w = 195
        chip_x0 = self.CONTENT_X0 + name_col_w
        chip_fs = 8.3
        row_h = 16

        def chip_width(label, bold=False):
            return fitz.get_text_length(label, fontname=(FONT_B if bold else FONT), fontsize=chip_fs) + 10

        def new_index_page(continued):
            p = self.new_page()
            title = "Index - Referees" + (" (cont.)" if continued else "")
            y0 = self.page_header(p, title)
            return p, p.number, y0

        # First index page is the one every "Index" nav button jumps to.
        # If the referee list is long enough to overflow it, later rows
        # spill onto further "(cont.)" pages -- see SKILL.md Gotchas
        # ("referee index overflow"). Those continuation pages don't get
        # their own bookmark; nothing needs to link to them directly.
        page, page_no, y = new_index_page(continued=False)
        self.mark("index:referees", page_no)

        for name, info in seen.items():
            r = info["ref"]
            games_for_ref = info["games"]
            first_game = games_for_ref[0]

            # CAS chip is right-aligned to the content edge, on the row's
            # first line, reserved space so game chips never collide with it
            cas_chip = None
            if r["cas_eligible"]:
                cas_label = f"L{r['next_level']} CAS"
                cas_w = chip_width(cas_label)
                cas_chip = (cas_label, f"cas:{first_game['id']}:{name}", cas_w)

            max_chip_x = self.CONTENT_X1 - (cas_chip[2] + 10 if cas_chip else 0)

            # Simulate the chip-wrapping *before* drawing anything, purely to
            # learn how tall this row will be -- so we can decide whether it
            # fits on the current page before committing any ink to it. Same
            # wrap rule as the real drawing loop below.
            sim_x = chip_x0
            lines_needed = 1
            for g in games_for_ref:
                w = chip_width(g["time"])
                if sim_x + w > max_chip_x:
                    lines_needed += 1
                    sim_x = chip_x0
                sim_x += w + 6
            row_height_needed = lines_needed * row_h

            if y + row_height_needed > self.CONTENT_Y1:
                page, page_no, y = new_index_page(continued=True)

            # referee name -- never bold/coloured for upgradable refs; the
            # "*" already in their level code is the only upgrade marker
            label = f"{name}   ({r['level_raw']})"
            page.insert_text(fitz.Point(self.CONTENT_X0, y + 12), label, fontsize=10,
                              fontname=FONT, color=NAVY)
            name_rect = fitz.Rect(self.CONTENT_X0, y, chip_x0 - 6, y + 16)
            self.link_to(page_no, name_rect, f"game:{first_game['id']}")

            cx, cy = chip_x0, y
            for g in games_for_ref:
                chip_label = g["time"]
                w = chip_width(chip_label)
                if cx + w > max_chip_x:
                    cx = chip_x0
                    cy += row_h
                rect = fitz.Rect(cx, cy, cx + w, cy + row_h)
                page.insert_textbox(rect, chip_label, fontsize=chip_fs,
                                     fontname=FONT, color=BLUE, align=1)
                self.link_to(page_no, rect, f"game:{g['id']}")
                cx += w + 6

            if cas_chip:
                cas_label, cas_target, cas_w = cas_chip
                rect = fitz.Rect(self.CONTENT_X1 - cas_w, y, self.CONTENT_X1, y + row_h)
                page.insert_textbox(rect, cas_label, fontsize=chip_fs,
                                     fontname=FONT, color=BLUE, align=2)
                self.link_to(page_no, rect, cas_target)

            row_bottom = max(cy + row_h, y + row_h)
            page.draw_line(fitz.Point(self.CONTENT_X0, row_bottom - 2), fitz.Point(self.CONTENT_X1, row_bottom - 2),
                            color=(0.85, 0.85, 0.85), width=0.5)
            y = row_bottom + 6
        return page_no

    def build_cas_page(self, game, r):
        level = r["next_level"]
        src_pno = CAS_LEVEL_PAGE[level]
        page = self.new_page()
        page_no = page.number
        self.mark(f"cas:{game['id']}:{r['name']}", page_no)

        y = self.nav_only_header(
            page,
            back=("< This game's sheet", f"game:{game['id']}"),
            extra=[("Pitch", "pitch")],
        )

        # Fit-to-box, not fit-to-width: CAS_CROP is taller relative to its
        # width than the content area is, so scaling to self.CONTENT_W alone (the
        # old behaviour) overran the bottom of the page -- see SKILL.md
        # Gotchas ("CAS sheet overflow"). Scale by whichever of width/height
        # is more restrictive, then centre horizontally in the leftover
        # space, same pattern as build_pitch_page().
        target_y0 = y + 6
        avail_w, avail_h = self.CONTENT_W, self.CONTENT_Y1 - target_y0
        scale = min(avail_w / CAS_CROP.width, avail_h / CAS_CROP.height)
        draw_w, draw_h = CAS_CROP.width * scale, CAS_CROP.height * scale
        target_x0 = self.CONTENT_X0 + (avail_w - draw_w) / 2
        tx, _ = self.make_transform(CAS_CROP, target_x0, target_y0, draw_w)
        target_rect = fitz.Rect(target_x0, target_y0, target_x0 + draw_w, target_y0 + draw_h)
        page.show_pdf_page(target_rect, self.cas_src, src_pno, clip=CAS_CROP)

        fields = CAS_FIELDS_BY_LEVEL[level]

        def place(field, text):
            # baseline-anchored + shrink-to-fit, same reasoning as the
            # breakpoint sheet's place() -- see SKILL.md Gotchas. Also paints
            # a white box behind the text first: the source form's blank
            # lines are a row of printed dots sitting at roughly the same
            # baseline our text uses, not a separate underline beneath it, so
            # writing straight over them let the dots show through our
            # letters like a strikethrough (see SKILL.md Gotchas -- "CAS
            # filled text looked messy").
            x0, x1, top, bottom = fields[field]
            fx0, fy0 = tx(x0, top)
            fx1, fy1 = tx(x1, bottom)
            page.draw_rect(fitz.Rect(fx0, fy0, fx1, fy1), color=(1, 1, 1), fill=(1, 1, 1))
            avail_w = (x1 - x0 - 4) * scale
            size = 7.2
            w = fitz.get_text_length(text, fontname=FONT_B, fontsize=size)
            if w > avail_w:
                size = max(5.5, size * avail_w / w)
            bx, by = tx(x0 + 2, bottom - 2)
            page.insert_text(fitz.Point(bx, by), text, fontsize=size, fontname=FONT_B, color=NAVY)

        place("refname", r["name"])
        place("location", self.tournament_name)  # "Assessment Location/Event:" -- event from the cover page
        place("division", game["category"])
        if fields["has_time_row"]:
            place("day", self.day_label)
            place("time", game["time"])
            place("field", game["pitch"])
        # Levels 1-2 have no Day/Time/Field row on the official form at all
        # (see CAS_FIELDS_BY_LEVEL) -- that context isn't lost, it's just not
        # duplicated here; the coach reaches this page via the breakpoint
        # sheet's "< This game's sheet" link, which has it.
        return page_no

    def build_rankings_page(self):
        page = self.new_page()
        page_no = page.number
        self.mark("rankings", page_no)
        y = self.page_header(page, "Today's Rankings")

        n = 30
        top, bottom = y + 6, self.CONTENT_Y1 - 6
        row_h = (bottom - top) / n
        num_col_w = 26
        for i in range(n):
            ry = top + i * row_h
            page.insert_textbox(fitz.Rect(self.CONTENT_X0, ry, self.CONTENT_X0 + num_col_w, ry + row_h),
                                 str(i + 1), fontsize=10, fontname=FONT_B, color=NAVY)
            page.draw_line(fitz.Point(self.CONTENT_X0 + num_col_w, ry + row_h - 2),
                            fitz.Point(self.CONTENT_X1, ry + row_h - 2), color=(0.8, 0.8, 0.8), width=0.6)
        return page_no

    def build_pitch_page(self):
        """Reference page showing the touch pitch diagram (dimensions,
        lines, sin bins). Linked from every breakpoint sheet and CAS sheet
        via a "Pitch" nav button (see `extra=` on their page_header calls)
        -- not added to the global Index/Rankings nav bar, since those two
        are the only page types the coach asked to jump from."""
        page = self.new_page()
        page_no = page.number
        self.mark("pitch", page_no)
        y = self.page_header(page, "Touch Pitch", "Field markings and dimensions")

        if os.path.exists(self.pitch_path):
            # Source image is fairly low-res (189x267px) -- fit-to-box at
            # native aspect ratio rather than stretching to the full
            # content width, so it doesn't get blown up more than needed.
            src = fitz.Pixmap(self.pitch_path)
            iw, ih = src.width, src.height
            avail_w, avail_h = self.CONTENT_W, self.CONTENT_Y1 - (y + 6)
            scale = min(avail_w / iw, avail_h / ih)
            draw_w, draw_h = iw * scale, ih * scale
            x0 = self.CONTENT_X0 + (avail_w - draw_w) / 2
            y0 = y + 6
            page.insert_image(fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h),
                               filename=self.pitch_path, keep_proportion=True)
        return page_no

    def build_breakpoint_page(self, game):
        page = self.new_page()
        page_no = page.number
        self.mark(f"game:{game['id']}", page_no)

        y = self.page_header(
            page, f"Breakpoint Sheet - Pitch {game['pitch']}  ·  {game['time']}  ·  {self.day_label}",
            f"{game['category']}: {game['title']}",
            back=("< Schedule", "front"),
            extra=[("Pitch", "pitch")],
        )

        target_y0 = y + 8
        tx, scale = self.make_transform(BP_CROP, self.CONTENT_X0, target_y0, self.CONTENT_W)
        target_rect = fitz.Rect(self.CONTENT_X0, target_y0,
                                 self.CONTENT_X0 + BP_CROP.width * scale, target_y0 + BP_CROP.height * scale)
        page.show_pdf_page(target_rect, self.breakpoint_src, 0, clip=BP_CROP)

        fs = 10.5 * scale
        fs_small = 7.6

        def place_line(col_idx, row, text, bold=False):
            x0 = BP_COLS[col_idx] + 4
            top, bottom = row
            bx, by = tx(x0, bottom - 3)
            page.insert_text(fitz.Point(bx, by), text, fontsize=fs_small,
                              fontname=(FONT_B if bold else FONT), color=NAVY)

        def place(col_idx, row, text, bold=False):
            # Referee-name cells are one row tall with no room to wrap --
            # insert_textbox silently drops the ENTIRE string if it doesn't
            # fit on one line (see SKILL.md Gotchas). Use baseline-anchored
            # insert_text instead, and auto-shrink the font so a long name
            # (e.g. "VENNING, Nia  (4S)") still fits on one line rather
            # than either wrapping or vanishing.
            x0, x1 = BP_COLS[col_idx] + 4, BP_COLS[col_idx + 1] - 4
            top, bottom = row
            avail_w = (x1 - x0) * scale
            fname = FONT_B if bold else FONT
            size = fs
            w = fitz.get_text_length(text, fontname=fname, fontsize=size)
            if w > avail_w:
                size = max(5.5, size * avail_w / w)
            bx, by = tx(x0, bottom - 3)
            page.insert_text(fitz.Point(bx, by), text, fontsize=size, fontname=fname, color=NAVY)

        place_line(1, BP_ROW_COACH_DATE, self.coach_name, bold=True)
        place_line(3, BP_ROW_COACH_DATE, self.day_label, bold=True)
        place_line(1, BP_ROW_CATEGORY_SLOT, game["category"], bold=True)
        place_line(3, BP_ROW_CATEGORY_SLOT, game["time"], bold=True)

        for i, r in enumerate(game["refs"]):
            label = f"{r['name']}  ({r['level_raw']})"
            # never bold for upgradable refs -- the "*" in their level code
            # is the only upgrade marker
            place(1 + i, BP_ROW_REFNAMES, label, bold=False)
            anchor_rect = fitz.Rect(*tx(BP_COLS[1 + i], BP_ROW_REFNAMES[0]),
                                     *tx(BP_COLS[2 + i], BP_ROW_REFNAMES[1]))
            if r["cas_eligible"]:
                self.link_to(page_no, anchor_rect, f"cas:{game['id']}:{r['name']}")

        upgradable = [r for r in game["refs"] if r["cas_eligible"]]
        if upgradable:
            names = ", ".join(f"{r['name']} (-> L{r['next_level']} CAS)" for r in upgradable)
            note_rect = fitz.Rect(self.CONTENT_X0, self.CONTENT_Y1 - 34, self.CONTENT_X1, self.CONTENT_Y1 - 8)
            page.insert_textbox(note_rect, f"Upgradable this game: {names}",
                                 fontsize=8, fontname=FONT, color=NAVY, align=0)
            for r in upgradable:
                self.link_to(page_no, note_rect, f"cas:{game['id']}:{r['name']}")
        return page_no

    def build_blank_breakpoint_page(self):
        """A completely blank breakpoint sheet at the very end of the pack,
        for an unplanned/impromptu game -- no fields prefilled."""
        page = self.new_page()
        page_no = page.number
        self.mark("blank_breakpoint", page_no)

        y = self.page_header(page, "Breakpoint Sheet - Spare Template",
                              "Blank -- fill in by hand for an extra game",
                              extra=[("Pitch", "pitch")])

        target_y0 = y + 8
        tx, scale = self.make_transform(BP_CROP, self.CONTENT_X0, target_y0, self.CONTENT_W)
        target_rect = fitz.Rect(self.CONTENT_X0, target_y0,
                                 self.CONTENT_X0 + BP_CROP.width * scale, target_y0 + BP_CROP.height * scale)
        page.show_pdf_page(target_rect, self.breakpoint_src, 0, clip=BP_CROP)
        return page_no

    # -- top level ----------------------------------------------------
    def build(self, games, out_path):
        # Fixed order (confirmed by the coach): cover -> schedule -> index
        # -> pitch diagram -> breakpoint sheets (grouped) -> CAS sheets
        # (grouped) -> rankings -> a blank spare breakpoint sheet, at the
        # very end.
        self.build_title_page()
        self.build_front_summary(games)
        self.build_referees_index(games)
        self.build_pitch_page()

        for g in games:
            self.build_breakpoint_page(g)

        for g in games:
            for r in g["refs"]:
                if r["cas_eligible"]:
                    self.build_cas_page(g, r)

        self.build_rankings_page()
        self.build_blank_breakpoint_page()

        self.resolve_links()
        self.out.save(out_path)
        return self.out.page_count


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="Path to games.json")
    ap.add_argument("--tournament", required=True, help="Tournament name for the title page")
    ap.add_argument("--day", required=True, help='Day label for the title page, e.g. "Day 1"')
    ap.add_argument("--coach", required=True, help="Coach name to prefill on every sheet")
    ap.add_argument("--out", required=True, help="Output PDF path")
    ap.add_argument("--device", default=DEFAULT_DEVICE, choices=sorted(DEVICE_PROFILES),
                     help=f"Target device for page size/margins (default: {DEFAULT_DEVICE}). "
                          "See SKILL.md 'Known coach devices' for which coach uses which.")
    ap.add_argument("--assets-dir", default=None,
                     help="Directory containing breakpoint_sheet.pdf, competency_sheets.pdf, "
                          "touch_europe_referee_logo.png (defaults to ../assets next to this script)")
    args = ap.parse_args()

    assets_dir = args.assets_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
    games = load_games(args.data)

    builder = PackBuilder(assets_dir, args.tournament, args.day, args.coach, device=args.device)
    n_pages = builder.build(games, args.out)
    print(f"Saved {n_pages} pages -> {args.out} ({builder.device_label}, "
          f"{builder.PAGE_W:.1f}x{builder.PAGE_H:.1f}pt)")


if __name__ == "__main__":
    main()
