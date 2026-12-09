"""
Canonical reMarkable Paper Pure page geometry + placement helpers.

The Paper Pure shares its screen panel/DPI with the reMarkable 2:
1404x1872 px @ 226 ppi (NOT the Paper Pro's 1620x2160 @ 229 -- an earlier,
wrong assumption in this workspace, corrected once the actual device was
confirmed). Toolbar-safe margins are asymmetric, matching the documented
rM2-panel safe zone: ~130px left (where the reMarkable toolbar overlays in
portrait), ~80px top, ~50px right/bottom.

This module is the SOURCE OF TRUTH for Paper Pure geometry in this set of
skills. `touch-ref-coaching-pack` and `touch-ref-cas-bps-templates` each
vendor their own copy of this exact file (skills are self-contained
packages with no cross-skill imports) -- if you ever change the numbers
here (new device, remeasured margins, etc.), update those copies too, and
regenerate anything built from stale geometry.
"""
import fitz  # PyMuPDF

PPI = 226
PAGE_W = 1404 / PPI * 72   # ~447.15pt
PAGE_H = 1872 / PPI * 72   # ~596.19pt

TOOLBAR_MARGIN = 130 / PPI * 72   # left edge, reserved for the reMarkable toolbar
TOP_MARGIN = 80 / PPI * 72        # top safe margin
SIDE_MARGIN = 50 / PPI * 72       # right / bottom safe margin

CONTENT_X0 = TOOLBAR_MARGIN
CONTENT_X1 = PAGE_W - SIDE_MARGIN
CONTENT_Y0 = TOP_MARGIN
CONTENT_Y1 = PAGE_H - SIDE_MARGIN
CONTENT_W = CONTENT_X1 - CONTENT_X0
CONTENT_H = CONTENT_Y1 - CONTENT_Y0

PX_W, PX_H = 1404, 1872
PDF_TO_PNG_MATRIX = fitz.Matrix(PPI / 72, PPI / 72)


def new_page(doc):
    """Add and return a blank, correctly-sized Paper Pure page to `doc`."""
    return doc.new_page(width=PAGE_W, height=PAGE_H)


def make_transform(crop, target_x0, target_y0, target_w):
    """Low-level: a (point_transform_fn, scale) pair for mapping arbitrary
    points out of `crop` (a fitz.Rect in source-space) into a region on the
    output page starting at (target_x0, target_y0) and `target_w` wide.
    Useful when you also need to hand-place extra text/links on top of an
    embedded form, at the same scale as the embedded content (see
    touch-ref-coaching-pack and touch-ref-cas-bps-templates for examples)."""
    scale = target_w / crop.width
    def tx(sx, sy):
        return (target_x0 + (sx - crop.x0) * scale,
                target_y0 + (sy - crop.y0) * scale)
    return tx, scale


def fit_rect(crop, x0=CONTENT_X0, y0=CONTENT_Y0, w=CONTENT_W, align="top", y1=CONTENT_Y1):
    """Return (target_rect, scale): where to place `crop` (a fitz.Rect in
    source-space) so it fills width `w` starting at (x0, y0), preserving
    aspect ratio. align="center" centers the placed content vertically
    within [y0, y1] instead of top-aligning it."""
    scale = w / crop.width
    target_h = crop.height * scale
    if align == "center":
        avail_h = y1 - y0
        y0 = y0 + max(0, (avail_h - target_h) / 2)
    target_rect = fitz.Rect(x0, y0, x0 + crop.width * scale, y0 + target_h)
    return target_rect, scale


def render_page_to_png(page, out_path, px_w=PX_W, px_h=PX_H):
    """Rasterize a Paper-Pure-sized page to an exact px_w x px_h PNG
    (pads/crops by a pixel if PyMuPDF's rounding lands one off)."""
    pix = page.get_pixmap(matrix=PDF_TO_PNG_MATRIX)
    if pix.width != px_w or pix.height != px_h:
        canvas = fitz.Pixmap(fitz.csRGB, (0, 0, px_w, px_h), False)
        canvas.set_rect(canvas.irect, (255, 255, 255))
        canvas.copy(pix, (0, 0, min(pix.width, px_w), min(pix.height, px_h)))
        pix = canvas
    pix.save(out_path)
