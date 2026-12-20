#!/usr/bin/env python3
"""Draw the thumbnails beside the publications from the first page of the actual papers.

A thumbnail is not a picture of the PDF. The tool reads the layout of the paper's first page (where every line of
text sits, how large it is, where the figures and rules are) and writes it into index.html as a small inline SVG:
one stroke per line of text, a box per figure. The page's stylesheet colours it, so it follows the light and the
dark theme, and no image file is needed.

Usage, from the root of the repository:

    python3 _tools/paper_thumbnail.py                       all papers listed in _tools/thumbnails.json
    python3 _tools/paper_thumbnail.py pub-ecce pub-topic     only these
    python3 _tools/paper_thumbnail.py pub-new=paper.pdf      a paper that is not in the list (a file or a URL)
    python3 _tools/paper_thumbnail.py --preview check.html   also write a sheet that shows each thumbnail, enlarged,
                                                            beside the real first page, to check the result
    python3 _tools/paper_thumbnail.py --dry-run              read and report, change nothing

To add a paper: give its <article> in index.html an id (pub-...), add the id and the URL of the PDF to
_tools/thumbnails.json, and run the tool. A click on the thumbnail opens the entry's "Paper" or "Preprint" link, or
its first link if it has neither.

Needs Python 3.9 or later and poppler (pdftotext, pdftoppm; `brew install poppler`). Nothing else.
The folder starts with an underscore so that GitHub Pages does not publish it.
"""
import argparse
import base64
import hashlib
import html
import json
import re
import statistics
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path(__file__).resolve().parent / "thumbnails.json"

# ------------------------------------------------------------------------------------------------------------------
# Reading the page
# ------------------------------------------------------------------------------------------------------------------

RE_PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')
RE_LINE = re.compile(r'<line xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</line>', re.S)
RE_WORD = re.compile(r'<word xMin="[\d.-]+" yMin="([\d.-]+)" xMax="[\d.-]+" yMax="([\d.-]+)">(.*?)</word>', re.S)
RE_HEADING = re.compile(r"^(\d+(\.\d+)*\.?\s+)?[A-Z][A-Za-z,:&\- ]{2,48}$")
RE_ABSTRACT = re.compile(r"^(abstract|summary)\b", re.I)

INK = 238          # a pixel darker than this is ink (0 black, 255 white)
CELL = 3           # ink is collected on a grid of CELL x CELL points
MIN_FIGURE = 22    # a region at least this wide and high (points) is a figure
MIN_RULE = 30      # a thin region at least this long is a rule


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True).stdout


def fetch(source, cache):
    """A local path stays as it is; a URL is downloaded once into the cache folder."""
    if not re.match(r"^https?://", source):
        path = Path(source).expanduser()
        if not path.is_file():
            sys.exit(f"no such file: {source}")
        return path
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (hashlib.sha1(source.encode()).hexdigest()[:16] + ".pdf")
    if not path.is_file():
        request = urllib.request.Request(source, headers={"User-Agent": "Mozilla/5.0 (compatible; paper-thumbnail-tool)"})
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
        if not data.startswith(b"%PDF"):
            sys.exit(f"not a PDF (the server may refuse downloads; save the file and pass id=path): {source}")
        path.write_bytes(data)
    return path


def read_lines(pdf, page):
    """Every line of text on the page: its box in points (origin top left) and its words."""
    xml = run("pdftotext", "-f", str(page), "-l", str(page), "-bbox-layout", str(pdf), "-").decode("utf-8", "replace")
    size = RE_PAGE.search(xml)
    if not size:
        sys.exit(f"pdftotext found no page {page} in {pdf}")
    width, height = float(size.group(1)), float(size.group(2))
    lines = []
    for x0, y0, x1, y1, inner in RE_LINE.findall(xml):
        x0, y0, x1, y1 = float(x0), float(y0), float(x1), float(y1)
        words = [(float(b) - float(a), html.unescape(t)) for a, b, t in RE_WORD.findall(inner)]
        text = " ".join(t for _, t in words).strip()
        if text and x1 > x0 and y1 > y0:
            # the size of the line is the height of its lowest real word: a raised footnote mark or a formula makes
            # the box of the line taller, but not the type larger
            real = [h for h, t in words if len(t) >= 3 and h > 0] or [h for h, _ in words if h > 0] or [y1 - y0]
            lines.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "w": x1 - x0, "h": min(real), "text": text})
    return width, height, lines


def read_ink(pdf, page, width, height, lines):
    """Where the page has ink that is not text: figures, boxes and rules.

    The page is rendered in grey at one pixel per point, the boxes of all text lines are painted white, and what is
    left is collected on a coarse grid and grouped into connected regions.
    """
    with tempfile.TemporaryDirectory() as tmp:
        run("pdftoppm", "-gray", "-r", "72", "-f", str(page), "-l", str(page), "-singlefile", str(pdf), str(Path(tmp) / "p"))
        raw = (Path(tmp) / "p.pgm").read_bytes()
    head = re.match(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s", raw)
    w, h = int(head.group(1)), int(head.group(2))
    pixels = bytearray(raw[head.end():head.end() + w * h])
    sx, sy = w / width, h / height
    for line in lines:                                      # paint the text white, with a margin for underlines
        x0, x1 = max(0, int(line["x0"] * sx) - 2), min(w, int(line["x1"] * sx) + 3)
        for y in range(max(0, int(line["y0"] * sy) - 2), min(h, int(line["y1"] * sy) + 4)):
            pixels[y * w + x0:y * w + x1] = b"\xff" * (x1 - x0)
    cols, rows = w // CELL + 1, h // CELL + 1
    grid = [bytearray(cols) for _ in range(rows)]
    for y in range(h):
        row = pixels[y * w:(y + 1) * w]
        if min(row) >= INK:
            continue
        cells = grid[y // CELL]
        for x, value in enumerate(row):
            if value < INK:
                cells[x // CELL] = 1
    # regions: cells that touch, or lie within two cells of each other
    regions, seen = [], [bytearray(cols) for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            if not grid[r][c] or seen[r][c]:
                continue
            stack, box = [(r, c)], [c, r, c, r]
            seen[r][c] = 1
            while stack:
                cr, cc = stack.pop()
                box = [min(box[0], cc), min(box[1], cr), max(box[2], cc), max(box[3], cr)]
                for nr in range(max(0, cr - 2), min(rows, cr + 3)):
                    for nc in range(max(0, cc - 2), min(cols, cc + 3)):
                        if grid[nr][nc] and not seen[nr][nc]:
                            seen[nr][nc] = 1
                            stack.append((nr, nc))
            regions.append([box[0] * CELL / sx, box[1] * CELL / sy, (box[2] + 1) * CELL / sx, (box[3] + 1) * CELL / sy])
    return regions


def merge(boxes, gap):
    """Join boxes that overlap or lie closer than `gap` points, until none do."""
    boxes = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]:
                    boxes[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    del boxes[j]
                    changed = True
                    break
            if changed:
                break
    return boxes


# ------------------------------------------------------------------------------------------------------------------
# Understanding the page
# ------------------------------------------------------------------------------------------------------------------

def analyse(pdf, page=1):
    """The layout of one page: its size, its lines sorted into kinds, its figures and its rules."""
    width, height, lines = read_lines(pdf, page)
    if not lines:
        sys.exit(f"no text on page {page} of {pdf} (a scanned paper cannot be read)")
    regions = read_ink(pdf, page, width, height, lines)

    # text set sideways in the margin (the arXiv stamp) is not part of the layout
    lines = [l for l in lines if not (l["y1"] - l["y0"] > 40 and l["y1"] - l["y0"] > 2 * l["w"])]

    figures = [b for b in merge([r for r in regions if r[2] - r[0] >= 6 and r[3] - r[1] >= 6], 8)
               if b[2] - b[0] >= MIN_FIGURE and b[3] - b[1] >= MIN_FIGURE]
    rules = [r for r in regions if r[3] - r[1] <= 2 * CELL and r[2] - r[0] >= MIN_RULE
             and not any(f[0] <= (r[0] + r[2]) / 2 <= f[2] and f[1] <= (r[1] + r[3]) / 2 <= f[3] for f in figures)]

    # the body size is the most common line height, weighted by the length of the lines
    weight = {}
    for l in lines:
        key = round(l["h"] * 2) / 2
        weight[key] = weight.get(key, 0) + l["w"]
    body = max(weight, key=weight.get)

    # the title: among the large lines in the upper part of the page, the run of neighbouring lines of one size
    # that covers the most area
    large = sorted((l for l in lines if l["y0"] < height * 0.45 and l["h"] >= body * 1.25), key=lambda l: l["y0"])
    runs = []
    for l in large:
        last = runs[-1][-1] if runs else None
        if last and abs(l["h"] - last["h"]) <= last["h"] * 0.08 and l["y0"] - last["y1"] <= last["h"]:
            runs[-1].append(l)
        else:
            runs.append([l])
    title = max(runs, key=lambda run: sum(l["w"] * l["h"] for l in run), default=[])
    title_bottom = max((l["y1"] for l in title), default=0)

    # the front matter (authors, affiliations) ends where the abstract or the first long run of body text begins
    start = min((l["y0"] for l in lines if RE_ABSTRACT.match(l["text"]) and l["y0"] >= title_bottom), default=None)
    if start is None:
        body_lines = sorted((l for l in lines if l["y0"] >= title_bottom and abs(l["h"] - body) <= body * 0.08
                             and l["w"] > width * 0.3), key=lambda l: l["y0"])
        start = body_lines[0]["y0"] if body_lines else title_bottom

    for l in lines:
        cx, cy = (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2
        if any(f[0] <= cx <= f[2] and f[1] <= cy <= f[3] for f in figures):
            l["kind"] = "s"                                  # text inside a figure
        elif any(l is t for t in title):
            l["kind"] = "t"
        elif l["y1"] <= start + 1:
            l["kind"] = "a"                                  # above the abstract: authors, affiliations, a date
        elif RE_ABSTRACT.match(l["text"]) and len(l["text"]) < 12:
            l["kind"] = "h"
        elif l["h"] >= body * 1.04 and l["w"] < width * 0.36 and RE_HEADING.match(l["text"]) and len(l["text"].split()) <= 7:
            l["kind"] = "h"
        elif l["h"] <= body * 0.93:
            l["kind"] = "s"                                  # footnotes, captions, the footer
        else:
            l["kind"] = "x"
    return {"width": width, "height": height, "lines": lines, "figures": figures, "rules": rules, "body": body}


# ------------------------------------------------------------------------------------------------------------------
# Drawing it
# ------------------------------------------------------------------------------------------------------------------

STROKE = {"t": 0.62, "a": 0.5, "h": 0.56, "x": 0.5, "s": 0.46}    # stroke width as a share of the line height


def draw(layout):
    """The inline SVG: a path per kind of line (one stroke per line), a rect per figure, a path for the rules."""
    w, h = round(layout["width"]), round(layout["height"])
    parts = []
    for f in layout["figures"]:
        parts.append('<rect class="f" x="%d" y="%d" width="%d" height="%d"/>' % (f[0], f[1], f[2] - f[0], f[3] - f[1]))
    if layout["rules"]:
        d = "".join("M%d %dh%d" % (r[0], (r[1] + r[3]) / 2, r[2] - r[0]) for r in layout["rules"])
        parts.append('<path class="r" d="%s"/>' % d)
    for kind in "xsaht":
        lines = [l for l in layout["lines"] if l["kind"] == kind]
        if not lines:
            continue
        stroke = statistics.median(l["h"] for l in lines) * STROKE[kind]
        d = "".join("M%d %dh%d" % (l["x0"], l["y1"] - l["h"] * 0.44, max(1, l["w"])) for l in sorted(lines, key=lambda l: (l["y0"], l["x0"])))
        parts.append('<path class="%s" stroke-width="%.1f" d="%s"/>' % (kind, stroke, d))
    return '<svg viewBox="0 0 %d %d" aria-hidden="true">%s</svg>' % (w, h, "".join(parts)), w, h


BADGE = ('<span class="pub-open" aria-hidden="true"><i><svg viewBox="0 0 24 24"><path d="M7 17L17 7M9 7h8v8"/></svg></i></span>')
RE_LINK = re.compile(r'<a href="([^"]+)"[^>]*>([^<]+)</a>')


def write_into(page, pub, svg, w, h):
    """Put the thumbnail into the article with this id (replacing an earlier one) and return the new page."""
    found = re.search(r'( *)<article class="([^"]*)" id="%s">\n(.*?)</article>' % re.escape(pub), page, re.S)
    if not found:
        sys.exit(f'index.html has no <article ... id="{pub}">')
    indent, classes, body = found.group(1), found.group(2), found.group(3)
    links_block = re.search(r'<div class="it-links">(.*?)</div>', body, re.S)
    links = RE_LINK.findall(links_block.group(1)) if links_block else []
    if not links:
        sys.exit(f"{pub} has no link a click could open")
    href, label = next(((u, t) for u, t in links if t.strip().lower() in ("paper", "preprint")), links[0])
    title = html.unescape(re.sub(r"<[^>]+>", "", re.search(r'<h3 class="it-title">(.*?)</h3>', body, re.S).group(1))).strip()
    target = "" if href.startswith("#") else ' target="_blank" rel="noopener"'
    action = "Open the " + label.strip().lower()
    thumb = '%s  <a class="pub-thumb" href="%s"%s title="%s" aria-label="%s" style="aspect-ratio:%d/%d">%s%s</a>\n' % (
        indent, html.escape(href, quote=True), target, action, html.escape(action + ": " + title, quote=True), w, h, svg, BADGE)
    body = re.sub(r' *<a class="pub-thumb".*?</a>\n', "", body, count=1, flags=re.S)
    if "has-thumb" not in classes.split():
        classes += " has-thumb"
    article = '%s<article class="%s" id="%s">\n%s%s</article>' % (indent, classes, pub, thumb, body)
    return page[:found.start()] + article + page[found.end():], href


# ------------------------------------------------------------------------------------------------------------------
# Checking it
# ------------------------------------------------------------------------------------------------------------------

PREVIEW_CSS = """
body{margin:28px;background:#f9f6ef;color:#193f49;font:14px/1.4 -apple-system,"Helvetica Neue",sans-serif}
h1{font-size:18px;margin:0 0 4px} p{margin:0 0 22px;color:#5b6d73}
.row{display:flex;gap:26px;align-items:flex-start;margin:0 0 34px;padding:0 0 30px;border-bottom:1px solid #e1dbca}
figure{margin:0} figcaption{font-size:12px;color:#5b6d73;margin:0 0 6px}
.sheet{display:block;background:#fffefb;border:1px solid #d8d1be;box-shadow:0 6px 16px rgba(25,63,73,.14)}
.sheet svg{display:block;width:100%;height:100%}
img.sheet{height:520px} .big{height:520px} .small{width:68px}
.t{stroke:#193f49} .h{stroke:#193f49;opacity:.8} .a{stroke:#375761;opacity:.62} .x{stroke:#375761;opacity:.36} .s{stroke:#375761;opacity:.26}
.r{stroke:#375761;opacity:.5;stroke-width:1} .f{fill:rgba(55,87,97,.10);stroke:rgba(55,87,97,.45);stroke-width:1.5}
path{fill:none}
"""


def preview(path, done):
    rows = []
    for pub, pdf, page, svg, w, h in done:
        with tempfile.TemporaryDirectory() as tmp:
            run("pdftoppm", "-png", "-r", "60", "-f", str(page), "-l", str(page), "-singlefile", str(pdf), str(Path(tmp) / "p"))
            png = (Path(tmp) / "p.png").read_bytes()
        data = base64.b64encode(png).decode()
        rows.append(
            '<h1>%s</h1><p>%s</p><div class="row">'
            '<figure><figcaption>the paper</figcaption><img class="sheet" src="data:image/png;base64,%s"></figure>'
            '<figure><figcaption>the thumbnail, enlarged</figcaption><span class="sheet big" style="aspect-ratio:%d/%d">%s</span></figure>'
            '<figure><figcaption>as on the page</figcaption><span class="sheet small" style="aspect-ratio:%d/%d">%s</span></figure>'
            "</div>" % (html.escape(pub), html.escape(str(pdf.name)), data, w, h, svg, w, h, svg))
    Path(path).write_text('<!doctype html><meta charset="utf-8"><title>Paper thumbnails</title><style>%s</style>%s'
                          % (PREVIEW_CSS, "".join(rows)))


def main():
    parser = argparse.ArgumentParser(description="Draw the publication thumbnails from the papers' first pages.")
    parser.add_argument("papers", nargs="*", help="ids from thumbnails.json, or id=file-or-URL; none means all")
    parser.add_argument("--index", default=str(ROOT / "index.html"), help="the page to write into")
    parser.add_argument("--page", type=int, default=1, help="the page of the paper to draw (default 1)")
    parser.add_argument("--preview", help="write a sheet that compares each thumbnail with the real page")
    parser.add_argument("--cache", default=str(Path(tempfile.gettempdir()) / "paper-thumbnails"), help="where downloads are kept")
    parser.add_argument("--dry-run", action="store_true", help="change nothing")
    args = parser.parse_args()

    listed = json.loads(CONFIG.read_text()) if CONFIG.is_file() else {}
    wanted = {}
    for item in args.papers or list(listed):
        pub, _, source = item.partition("=")
        if not source and pub not in listed:
            sys.exit(f"{pub} is not in {CONFIG.name}; pass {pub}=file-or-URL")
        wanted[pub] = source or listed[pub]

    index = Path(args.index)
    page_html = index.read_text()
    done = []
    for pub, source in wanted.items():
        pdf = fetch(source, Path(args.cache))
        layout = analyse(pdf, args.page)
        svg, w, h = draw(layout)
        page_html, href = write_into(page_html, pub, svg, w, h)
        kinds = {k: sum(1 for l in layout["lines"] if l["kind"] == k) for k in "tahxs"}
        print("%-16s %dx%d  title %d, front matter %d, headings %d, text %d, small %d, figures %d, rules %d  ->  %s" % (
            pub, w, h, kinds["t"], kinds["a"], kinds["h"], kinds["x"], kinds["s"], len(layout["figures"]), len(layout["rules"]), href))
        done.append((pub, pdf, args.page, svg, w, h))
    if args.preview:
        preview(args.preview, done)
        print("preview:", args.preview)
    if not args.dry_run:
        index.write_text(page_html)
        print("written:", index)


if __name__ == "__main__":
    main()
