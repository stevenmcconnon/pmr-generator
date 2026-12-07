"""Turn a Draft into a PDF in the prior report's visual system (SPEC §1.19).

Colours, fonts and section order come from template.toml. The output is byte-for-byte repeatable
(ReportLab `invariant`), so two runs on the same draft give the same file.
"""

from __future__ import annotations

import math
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import HorizontalBarChart, VerticalBarChart
from reportlab.graphics.charts.linecharts import HorizontalLineChart
from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.shapes import Drawing, Rect, String
from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, HRFlowable, KeepTogether, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

from .report import MARKER, Block, Draft

MARGIN = 54
WIDTH = letter[0] - 2 * MARGIN


def _markup(text: str, track: bool = False) -> str:
    """Keep bold tags and turn claim markers into layout anchors in tracked text."""
    safe = escape(text).replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>")
    return MARKER.sub(lambda m: f'<link href="pmr-claim:{m[1]}">{m[2]}</link>' if track else m[2], safe)


def _styles(st: dict) -> dict[str, ParagraphStyle]:
    navy, font, size = HexColor(st["navy"]), st["font"], st["body_size"]
    bold = font + "-Bold"
    return {
        "body": ParagraphStyle("body", fontName=font, fontSize=size, leading=size * 1.52, alignment=TA_JUSTIFY, spaceAfter=7),
        "line": ParagraphStyle("line", fontName=font, fontSize=size, leading=size * 1.6),
        "lead": ParagraphStyle("lead", fontName=bold, fontSize=size, leading=size * 1.5, spaceBefore=4, spaceAfter=2),
        "h1": ParagraphStyle("h1", fontName=bold, fontSize=15, leading=19, textColor=navy, spaceAfter=3),
        "h2": ParagraphStyle("h2", fontName=bold, fontSize=10, leading=13, textColor=navy, spaceBefore=8, spaceAfter=5),
        "note": ParagraphStyle("note", fontName=font, fontSize=7.6, leading=10.4, textColor=HexColor(st["muted"]), spaceAfter=7),
        "pending": ParagraphStyle("pending", fontName=font + "-Oblique", fontSize=size, leading=size * 1.52,
                                  alignment=TA_JUSTIFY, spaceAfter=7),
        "cover": ParagraphStyle("cover", fontName=bold, fontSize=23, leading=28, textColor=navy, spaceAfter=6),
        "cover_sub": ParagraphStyle("cover_sub", fontName=font, fontSize=12, leading=16),
        "cover_small": ParagraphStyle("cover_small", fontName=font, fontSize=7, leading=12),
        "toc": ParagraphStyle("toc", fontName=font, fontSize=size, leading=size * 1.75),
    }


def _table(block: Block, st: dict) -> Table:
    rows, small = block.rows, block.data.get("small", False)
    n = len(rows[0])
    size = (6.4 if n > 8 else 7.0) if small else 7.2
    align = block.data.get("align") or "l" + "r" * (n - 1)
    cell = lambda text, i, head: Paragraph(_markup(str(text), track=True), ParagraphStyle(  # noqa: E731
        "c", fontName=st["font"] + ("-Bold" if head else ""), fontSize=size, leading=size + 2.2,
        textColor=white if head else HexColor("#000000"), alignment={"l": 0, "r": 2, "c": 1}[align[i]]))
    data = [[cell(v, i, r == 0) for i, v in enumerate(row)] for r, row in enumerate(rows)]
    if block.data.get("widths"):
        widths = [WIDTH * f for f in block.data["widths"]]
    else:  # size number columns to their widest entry; the first column takes what is left and may wrap
        longest = lambda i: max(stringWidth(w, st["font"] + "-Bold", size)  # noqa: E731
                                for row in rows for w in MARKER.sub(r"\2", str(row[i])).split() or [""])
        widths = [longest(i) + 9 for i in range(1, n)]
        spare = WIDTH - sum(widths)
        first = min(max(spare, WIDTH * 0.16), WIDTH * 0.34) if align[0] == "l" else spare / n
        extra = (WIDTH - first - sum(widths)) / max(n - 1, 1)
        widths = [first] + [w + extra for w in widths]
    table = Table(data, colWidths=widths, repeatRows=1)
    rule = HexColor(st["rule"])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HexColor(st["navy"])),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, HexColor(st["stripe"])]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, rule), ("BOX", (0, 0), (-1, -1), 0.4, rule),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    table.hAlign = "LEFT"
    return table


def _axis(lo: float, hi: float, ticks: int = 5) -> tuple[float, float, float]:
    """A tidy (min, max, step) that contains lo..hi."""
    span = (hi - lo) or 1.0
    raw = span / ticks
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def _legend(d: Drawing, names: list[str], colors: list, x: float, y: float, st: dict, vertical: bool = False) -> None:
    for i, name in enumerate(names):
        d.add(Rect(x, y, 6, 6, fillColor=colors[i], strokeColor=None))
        d.add(String(x + 10, y, _markup(name).replace("&amp;", "&"), fontName=st["font"], fontSize=7.4,
                     fillColor=HexColor("#000000") if vertical else colors[i]))
        if vertical:
            y -= 14.5
        else:
            x += 22 + len(name) * 4.1


def _chart(block: Block, st: dict) -> Drawing:
    data, kind = block.data, block.data["type"]
    colors = [HexColor(x) for x in st["chart"]]
    names = [MARKER.sub(r"\2", x) for x in data["categories"]]
    series = data["series"]
    values = [s["values"] for s in series]
    labels = [[MARKER.sub(r"\2", x) for x in s.get("labels", [])] for s in series]
    height = {"bars": 190, "lines": 165, "pie": 190, "hbars": 28 + 15.6 * len(names) + 30}[kind]
    d = Drawing(WIDTH, height)
    d.add(String(24, height - 12, data["title"], fontName=st["font"] + "-Bold", fontSize=10, fillColor=HexColor(st["navy"])))
    flat = [v for vs in values for v in vs]
    if kind == "pie":
        pie = Pie()
        pie.x, pie.y, pie.width, pie.height = 24, 14, 150, 150
        pie.data, pie.direction, pie.startAngle = values[0], "clockwise", 90
        pie.slices.strokeColor, pie.slices.strokeWidth = white, 0.6
        for i in range(len(names)):
            pie.slices[i].fillColor = colors[i % len(colors)]
        d.add(pie)
        _legend(d, names, [colors[i % len(colors)] for i in range(len(names))], 205, height - 44, st, vertical=True)
        return d
    if kind == "lines":
        chart = HorizontalLineChart()
        chart.x, chart.y, chart.width, chart.height = 46, 26, 340, height - 62
        lo, hi, step = _axis(min(flat) * 0.9, max(flat) * 1.04)
        for i in range(len(series)):
            chart.lines[i].strokeColor, chart.lines[i].strokeWidth = colors[i], 1.6
    else:
        chart = VerticalBarChart() if kind == "bars" else HorizontalBarChart()
        lo, hi, step = _axis(min(0.0, min(flat)), max(0.0, max(flat)) * (1.0 if kind == "bars" else 1.08))
        if kind == "bars":
            chart.x, chart.y, chart.width, chart.height = 46, 30, 320, height - 66
            chart.groupSpacing, chart.barSpacing = 26, 2
        else:
            values, names, labels = [list(reversed(v)) for v in values], list(reversed(names)), [list(reversed(x)) for x in labels]
            chart.x, chart.y, chart.width, chart.height = 92, 24, 290, height - 52
            chart.barWidth, chart.groupSpacing = 9, 3
        for i in range(len(series)):
            chart.bars[i].fillColor, chart.bars[i].strokeColor = colors[i], HexColor("#000000")
            chart.bars[i].strokeWidth = 0.4
        if any(labels):
            chart.barLabelFormat, chart.barLabelArray = "values", labels
            chart.barLabels.fontName, chart.barLabels.fontSize, chart.barLabels.nudge = st["font"], 7, 6
            if kind == "hbars":
                chart.barLabels.boxAnchor, chart.barLabels.nudge = "w", 2
    chart.data = values
    chart.valueAxis.valueMin, chart.valueAxis.valueMax, chart.valueAxis.valueStep = lo, hi, step
    chart.valueAxis.labels.fontName = chart.categoryAxis.labels.fontName = st["font"]
    chart.valueAxis.labels.fontSize = chart.categoryAxis.labels.fontSize = 7
    chart.valueAxis.labelTextFormat = "%g"
    chart.categoryAxis.categoryNames = names
    if kind == "bars":
        chart.categoryAxis.labels.dy = -min(0.0, lo) / ((hi - lo) or 1) * -chart.height - 2 if lo < 0 else 0
    d.add(chart)
    if len(series) > 1:
        _legend(d, [s["name"] for s in series], colors, 30 + len(data["title"]) * 5.6, height - 12, st)
    return d


class _Anchor(Flowable):
    """Takes no space; marks where a block starts so its page can be recorded for the manifest."""

    def __init__(self, block_id: str) -> None:
        super().__init__()
        self.block_id = block_id

    def wrap(self, *_):
        return 0, 0

    def draw(self) -> None:
        pass


class _Doc(BaseDocTemplate):
    def afterFlowable(self, flowable) -> None:
        if isinstance(flowable, _Anchor):
            self.started[flowable.block_id] = self.page


class _ClaimCanvas(Canvas):
    """Collect ReportLab's text-run rectangles without writing links into the client PDF."""

    def __init__(self, *args, regions: dict, **kwargs):
        super().__init__(*args, **kwargs)
        self.regions = regions

    def linkURL(self, url, rect, relative=0, **kwargs):
        if url.startswith("pmr-claim:"):
            self.record_region(url.removeprefix("pmr-claim:"), rect, relative)
            return
        super().linkURL(url, rect, relative=relative, **kwargs)

    def record_region(self, key, rect, relative=1):
        x0, y0, x1, y1 = self._absRect(rect, relative)
        height = self._pagesize[1]
        self.regions.setdefault(key, []).append((self.getPageNumber(), (x0, height - y1, x1, height - y0)))


class _TrackedParagraph(Paragraph):
    """Track the whole prose box because justification shifts individual word positions."""

    region_key = ""

    def split(self, availWidth, availHeight):
        parts = super().split(availWidth, availHeight)
        for part in parts:
            part.region_key = self.region_key
        return parts

    def draw(self):
        if self.region_key:
            self.canv.record_region(self.region_key, (0, 0, self.width, self.height))
        return super().draw()


def _flowables(draft: Draft, template: dict) -> list:
    st, sty = template["style"], _styles(template["style"])
    firm = draft.firm
    rule = HRFlowable(width="100%", thickness=0.9, color=HexColor("#8A94A6"), spaceBefore=1, spaceAfter=9)
    out: list = [Spacer(1, 96), Paragraph(_markup(draft.client_name), sty["cover"]),
                 Paragraph(_markup(firm["report_title"]), sty["cover"]), Paragraph(draft.quarter_label, sty["cover_sub"]),
                 Spacer(1, 200), Paragraph(_markup(f"Prepared by {firm['name']}"), sty["cover_sub"]), Spacer(1, 4),
                 Paragraph(_markup(firm["confidentiality"]), sty["cover_small"]), PageBreak(),
                 Paragraph("Contents", sty["h1"]), rule]
    out += [Paragraph(_markup(f"{i}. {s.title}"), sty["toc"]) for i, s in enumerate(draft.sections, start=1)]
    for s in draft.sections:
        out.append(PageBreak() if s.page else CondPageBreak(90))
        out += [Paragraph(_markup(s.title), sty["h1"]), rule] if s.level == 1 else [Paragraph(_markup(s.title), sty["h2"])]
        for b in s.blocks:
            out.append(_Anchor(b.id))
            if b.kind == "table":
                table = _table(b, st)
                heading = [Paragraph(_markup(b.data["heading"]), sty["h2"])] if b.data.get("heading") else []
                out += [KeepTogether(heading + [table]) if b.data.get("keep") else table, Spacer(1, 8)]
            elif b.kind == "chart":
                out += [_chart(b, st), Spacer(1, 6)]
            else:
                style = sty["pending" if b.status != "ok" else {"p": "body"}.get(b.kind, b.kind)]
                for part in b.text.split("\n\n"):
                    paragraph = _TrackedParagraph(_markup(part), style)
                    paragraph.region_key = f"prose:{b.id}"
                    out.append(paragraph)
    return out


def render(draft: Draft, template: dict, path: Path, final: bool) -> tuple[dict[str, int], dict]:
    """Write the PDF and return the block pages and exact rectangles of inline claims."""
    st, firm = template["style"], draft.firm

    def footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(st["font"], 7)
        canvas.setFillColor(HexColor(st["footer"]))
        canvas.drawString(MARGIN - 6, 34, f"{firm['name']}  |  {firm['confidentiality']}")
        canvas.drawRightString(letter[0] - MARGIN + 6, 34, f"Page {doc.page}")
        if not final:
            canvas.drawCentredString(letter[0] / 2, 34, "DRAFT — not yet reviewed and approved")
        canvas.restoreState()

    doc = _Doc(str(path), pagesize=letter, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=50,
                          bottomMargin=56, invariant=1, author=firm["name"],
                          title=f"{draft.client_code} {firm['report_title']} - {draft.quarter_label}")
    frame = Frame(MARGIN, 56, WIDTH, letter[1] - 50 - 56, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates(PageTemplate(id="page", frames=[frame], onPage=footer))
    doc.started = {}
    regions = {}
    doc.build(_flowables(draft, template), canvasmaker=lambda *a, **kw: _ClaimCanvas(*a, regions=regions, **kw))
    return doc.started, regions
