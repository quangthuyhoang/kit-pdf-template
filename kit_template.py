# /// script
# requires-python = ">=3.10"
# dependencies = ["reportlab>=4", "pypdf>=4", "pyyaml>=6"]
# ///
"""Re-dress a kit cut-sheet PDF with the Littel Lifts page template.

The pieces (black cut outlines and green engraving) are copied from the source PDF
exactly as drawn, so their scale never changes. Everything around them is redrawn
from the kit file: title line, sub line, logo, scale bars, footer notes and QR code.

    uv run kit_template.py pirate-ship.yaml
    uv run kit_template.py source.pdf -o out.pdf          # defaults, wordmark logo

Licenses: reportlab (BSD), pypdf (BSD), PyYAML (MIT).
"""
from __future__ import annotations

import argparse
import io
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, NameObject
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

MM = 72 / 25.4
INK = (0, 0, 0)
GRAY = (0.3333, 0.3333, 0.3333)
EDGE = 18.0            # page margin used by the original layout, in points
BODY_TOP_GAP = 52.0    # header height: the pieces area starts this far below the top
BODY_BOTTOM = 57.685   # footer height: the pieces area starts this far above the bottom

DEFAULTS = {
    "title": None,                 # None = take it from the source PDF ("Pirate Ship model")
    "version": None,               # None = take it from the source, "now" = current UTC time, or any text
    "subtitle": None,              # None = take it from the source ("Re-packed · US Letter (...)")
    "logo": {"type": "wordmark", "height_mm": 8.5},
    "qr": {"url": "keep", "size_mm": 11.0},
    "notes": [
        {"text": "Print at Actual size / 100%, not Fit to page.", "bold": True},
        {"text": "Check the scale bar with a ruler.", "gray": True},
        {"text": "Outline at finished size, without kerf.", "gray": True},
        {"text": "Made with kits.littellifts.com"},
    ],
    "scale_bars": True,
}

BRAND = {"ink": (0x12 / 255, 0x23 / 255, 0x3D / 255),        # --v2-ink
         "brand": (0xC2 / 255, 0x4A / 255, 0x0C / 255),      # --v2-brand
         "tint": (1.0, 0xF3 / 255, 0xEA / 255),              # --v2-brand-tint
         "badge_ink": (0xB8 / 255, 0x46 / 255, 0x0B / 255)}  # --v2-brand-ink


# ---------------------------------------------------------------- reading the source PDF

GEOM_OPS = {b"m", b"l", b"c", b"v", b"y", b"re"}


def _groups(ops):
    """Split a page's operations into top-level groups: q...Q blocks, BT...ET blocks, single ops."""
    out, cur, depth, in_text = [], [], 0, False
    for operands, op in ops:
        cur.append((operands, op))
        if op == b"q":
            depth += 1
        elif op == b"Q":
            depth -= 1
        elif op == b"BT":
            in_text = True
        elif op == b"ET":
            in_text = False
        if depth == 0 and not in_text:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _bbox(group):
    xs, ys = [], []
    for operands, op in group:
        if op not in GEOM_OPS:
            continue
        nums = [float(v) for v in operands]
        if op == b"re":
            x, y, w, h = nums
            xs += [x, x + w]
            ys += [y, y + h]
        else:
            xs += nums[0::2]
            ys += nums[1::2]
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _is_text(group):
    return any(op == b"BT" for _, op in group)


def _is_fill_only(group):
    ops = {op for _, op in group}
    return bool(ops & {b"f", b"F", b"f*"}) and not ops & {b"S", b"s", b"B", b"b"}


def split_page(page):
    """Return (pieces_ops, qr_ops, header_text_lines) for one source page."""
    w = float(page.mediabox.width)
    h = float(page.mediabox.height)
    cs = ContentStream(page.get_contents(), page.pdf)
    pieces, qr, texts = [], [], []
    for g in _groups(cs.operations):
        if _is_text(g):
            for operands, op in g:
                if op == b"Tj":
                    texts.append(str(operands[0]))
            continue
        bb = _bbox(g)
        if bb is None:
            continue
        x0, y0, x1, y1 = bb
        in_body = y0 >= BODY_BOTTOM - 1 and y1 <= h - BODY_TOP_GAP + 1 + 1e-6 or (
            # the clip block that holds every piece spans exactly the body area
            any(op == b"W" for _, op in g))
        if in_body:
            pieces.append(g)
        elif _is_fill_only(g) and x0 > w * 0.75 and y1 < BODY_BOTTOM:
            qr.append(g)
        # anything else is header or footer furniture, which the template redraws
    return pieces, qr, texts


def ops_bytes(groups, page):
    cs = ContentStream(None, page.pdf)
    cs.operations = [o for g in groups for o in g]
    return cs.get_data()


def parse_header(texts):
    """('Pirate Ship model', '2026-12-15 21:42 UTC', 'Re-packed · US Letter (...)')"""
    title = version = sub = None
    if texts:
        m = re.match(r"(.*?)\s*·\s*version of\s*(.*)$", texts[0])
        title, version = (m.group(1), m.group(2)) if m else (texts[0], None)
    if len(texts) > 1:
        sub = re.sub(r"\s*·\s*page \d+ of \d+\s*$", "", texts[1])
    return title, version, sub


# ---------------------------------------------------------------- drawing the template

def draw_header(c, w, h, title_line, sub_line):
    c.setFillColorRGB(*INK)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(EDGE, h - 29.9055, title_line)
    c.setFont("Helvetica", 7.5)
    c.drawString(EDGE, h - 43.5118, sub_line)


def draw_wordmark(c, right, top, height):
    """Littel / Lifts stacked, with a 'Kits' pill beside it (the admin console's logo)."""
    fs = height / 1.84                         # two lines at line-height 0.92
    c.setFont("Helvetica-Bold", fs)
    word_w = max(c.stringWidth(t, "Helvetica-Bold", fs) for t in ("Littel", "Lifts"))
    bfs = fs * 0.62
    bw = c.stringWidth("Kits", "Helvetica-Bold", bfs) + bfs * 1.6
    bh = bfs * 1.55
    gap = fs * 0.45
    x = right - (word_w + gap + bw)
    c.setFillColorRGB(*BRAND["ink"])
    c.drawString(x, top - fs * 0.80, "Littel")
    c.setFillColorRGB(*BRAND["brand"])
    c.drawString(x, top - fs * 0.80 - fs * 0.92, "Lifts")
    bx, by = x + word_w + gap, top - height / 2 - bh / 2
    c.setFillColorRGB(*BRAND["tint"])
    c.setStrokeColorRGB(*BRAND["brand"])
    c.setLineWidth(0.4)
    c.roundRect(bx, by, bw, bh, bh / 2, stroke=1, fill=1)
    c.setFillColorRGB(*BRAND["badge_ink"])
    c.setFont("Helvetica-Bold", bfs)
    c.drawCentredString(bx + bw / 2, by + bh / 2 - bfs * 0.36, "Kits")


def draw_logo(c, w, h, logo, base_dir):
    if not logo or logo.get("type") == "none":
        return
    height = float(logo.get("height_mm", 8.5)) * MM
    right, top = w - EDGE, h - EDGE
    if logo.get("type", "wordmark") == "wordmark" and not logo.get("file"):
        draw_wordmark(c, right, top, height)
        return
    path = Path(logo["file"])
    if not path.is_absolute():
        path = base_dir / path
    img = ImageReader(str(path))
    iw, ih = img.getSize()
    lw = height * iw / ih
    c.drawImage(img, right - lw, top - height, lw, height, mask="auto")


def draw_scale_bars(c):
    c.setStrokeColorRGB(*GRAY)

    def bar(y, length, step, n_ticks, label):
        c.setLineWidth(0.8504)
        c.line(EDGE, y, EDGE + length, y)
        c.setLineWidth(0.5669)
        for i in range(n_ticks + 1):
            x = EDGE + i * step
            big = i in (0, n_ticks)
            c.line(x, y, x, y + (5.6693 if big else 3.4016))
        c.setFillColorRGB(*INK)
        c.setFont("Helvetica", 6.5)
        c.drawString(EDGE + length + 5.6693, y - 0.5669, label)

    bar(44.9291, 100 * MM, 10 * MM, 10, "100 mm")
    bar(26.5039, 4 * 72, 72, 4, "4 in")


def draw_notes(c, notes):
    y = 50.8819
    for n in notes:
        c.setFont("Helvetica-Bold" if n.get("bold") else "Helvetica", 6.5)
        c.setFillColorRGB(*(GRAY if n.get("gray") else INK))
        c.drawString(351.3543, y, n["text"])
        y -= 9.0709


def draw_qr(c, w, url, size):
    widget = QrCodeWidget(url, barBorder=0)
    x0, y0, x1, y1 = widget.getBounds()
    d = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    d.add(widget)
    renderPDF.draw(d, c, w - EDGE - size, EDGE)


def overlay_page(w, h, cfg, page_no, n_pages, base_dir, draw_qr_code):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(w, h))
    title_line = cfg["title"] + (f" · version of {cfg['version']}" if cfg.get("version") else "")
    sub_line = " · ".join(t for t in (cfg.get("subtitle"), f"page {page_no} of {n_pages}") if t)
    draw_header(c, w, h, title_line, sub_line)
    draw_logo(c, w, h, cfg.get("logo"), base_dir)
    if cfg.get("scale_bars", True):
        draw_scale_bars(c)
    draw_notes(c, cfg.get("notes") or [])
    if draw_qr_code:
        draw_qr(c, w, cfg["qr"]["url"], float(cfg["qr"].get("size_mm", 11.0)) * MM)
    c.showPage()
    c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


# ---------------------------------------------------------------- putting it together

def build(cfg, base_dir, out_path):
    sources = cfg["sources"]
    pages = []                                  # (reader, page) in order
    for s in sources:
        spec = s if isinstance(s, dict) else {"file": s}
        p = Path(spec["file"])
        reader = PdfReader(str(p if p.is_absolute() else base_dir / p))
        want = spec.get("pages")                # e.g. [1, 3]; default every page
        idx = [i - 1 for i in want] if want else range(len(reader.pages))
        pages += [reader.pages[i] for i in idx]

    first_title, first_version, first_sub = parse_header(split_page(pages[0])[2])
    cfg = {**cfg}
    cfg["title"] = cfg.get("title") or first_title or "Kit"
    v = cfg.get("version")
    cfg["version"] = (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if v == "now"
                      else first_version if v is None else (v or None))
    cfg["subtitle"] = first_sub if cfg.get("subtitle") is None else cfg["subtitle"]
    keep_qr = str(cfg["qr"].get("url", "keep")).lower() == "keep"
    show_qr = cfg["qr"].get("url") not in (None, False, "none")

    writer = PdfWriter()
    n = len(pages)
    for i, page in enumerate(pages):
        pieces, qr, _ = split_page(page)
        keep = pieces + (qr if keep_qr and show_qr else [])
        new = writer.add_page(page)
        new[NameObject("/Contents")] = writer._add_object(_stream(writer, ops_bytes(keep, page)))
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        new.merge_page(overlay_page(w, h, cfg, i + 1, n, base_dir, show_qr and not keep_qr))
    writer.add_metadata({"/Title": f"{cfg['title']}: cut sheets", "/Producer": "kit_template.py"})
    with open(out_path, "wb") as f:
        writer.write(f)
    return n


def _stream(writer, data):
    from pypdf.generic import StreamObject
    s = StreamObject()
    s.set_data(data)
    return s


def load_config(args):
    if args.source.suffix.lower() in (".yaml", ".yml", ".json"):
        base_dir = args.source.parent
        user = yaml.safe_load(args.source.read_text()) or {}
    else:
        base_dir = Path.cwd()
        user = {"sources": [str(args.source)]}
    cfg = {**DEFAULTS, **user}
    cfg["logo"] = {**DEFAULTS["logo"], **(user.get("logo") or {})} if user.get("logo") is not False else None
    cfg["qr"] = {**DEFAULTS["qr"], **(user.get("qr") or {})}
    if args.title:
        cfg["title"] = args.title
    if args.logo:
        cfg["logo"] = {**cfg["logo"], "type": "image", "file": str(Path(args.logo).resolve())}
    if args.qr:
        cfg["qr"]["url"] = args.qr
    if "sources" not in cfg:
        sys.exit("The kit file needs a 'sources' list with at least one PDF.")
    out = args.output or user.get("output") or Path(cfg["sources"][0] if isinstance(cfg["sources"][0], str)
                                                    else cfg["sources"][0]["file"]).stem + " - template.pdf"
    out = Path(out)
    return cfg, base_dir, out if out.is_absolute() else base_dir / out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path, help="kit file (.yaml/.json) or a cut-sheet PDF")
    ap.add_argument("-o", "--output", type=Path)
    ap.add_argument("--title", help="override the title")
    ap.add_argument("--logo", help="logo image file (PNG/JPG) instead of the wordmark")
    ap.add_argument("--qr", help="URL for the QR code, or 'keep' to keep the source's QR code")
    args = ap.parse_args()
    cfg, base_dir, out = load_config(args)
    n = build(cfg, base_dir, out)
    print(f"Wrote {out} ({n} pages)")


if __name__ == "__main__":
    main()
