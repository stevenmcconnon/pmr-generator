"""Read the unstructured sources: manager reports and one-pagers (PyMuPDF) and the outlook deck (python-pptx)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import pymupdf
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from .contracts import Quarter, Source
from .entities import Match, Resolver


@dataclass
class Chunk:
    text: str
    source: Source


@dataclass
class Doc:
    rel: str
    pages: list[str]
    fund: str | None = None  # the canonical fund this document was matched to

    @property
    def text(self) -> str:
        return "\n".join(self.pages)

    def chunks(self) -> list[Chunk]:
        """Paragraph-sized pieces, each with its page, for search and citation."""
        out: list[Chunk] = []
        for i, page in enumerate(self.pages, start=1):
            short = False  # a run of short pieces is a table read cell by cell: keep it together
            for para in (" ".join(p.split()) for p in re.split(r"\n\s*\n", page) if p.strip()):
                if short and len(para) <= 60:
                    out[-1].text += " | " + para
                else:
                    out.append(Chunk(para, Source(self.rel, page=i)))
                short = len(para) <= 60
        return out


@dataclass
class Slide:
    number: int
    title: str
    text: str
    images: list[tuple[bytes, str]] = field(default_factory=list)  # (bytes, media type)


def read_pdf(path: Path, rel: str) -> Doc:
    with pymupdf.open(path) as doc:
        pages = []
        for pg in doc:
            blocks = sorted((b for b in pg.get_text("blocks") if b[6] == 0), key=lambda b: (b[1], b[0]))
            pages.append("\n\n".join(b[4].strip() for b in blocks))
        return Doc(rel, pages)


def match_fund(doc: Doc, resolver: Resolver) -> Match:
    """Find which known fund a document is about, from its file name and the short lines on its first page."""
    stem = re.sub(r"(?i)(?<![0-9a-z])[1-4]q\d{2,4}(?![0-9])", " ", Path(doc.rel).stem).replace("_", " ")
    labels = [(stem.strip(), "file name")] + [(ln.strip(), "page 1") for ln in (doc.pages[0] if doc.pages else "").splitlines()
                                             if 3 < len(ln.strip()) <= 80 and not Quarter.in_text(ln)]
    found = [m for label, where in labels
             if (m := resolver.resolve(label, f"{doc.rel} ({where})", record=False)).entity]
    entities = {m.entity for m in found}
    if len(entities) == 1:
        best = next((m for m in found if m.status == "exact"), found[0])
    elif len(entities) > 1:
        best = Match(stem, doc.rel, "", None, "ambiguous", "labels in the document match several funds: " + ", ".join(sorted(entities)))
    else:
        best = resolver.resolve(stem, f"{doc.rel} (file name)", record=False)
    resolver.trace.append(best)
    return best


def read_deck(path: Path | BytesIO) -> list[Slide]:
    slides = []
    for i, s in enumerate(Presentation(path).slides, start=1):
        texts = [sh.text_frame.text.strip() for sh in s.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        images = [(sh.image.blob, sh.image.content_type) for sh in s.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE]
        slides.append(Slide(i, texts[0] if texts else "", "\n".join(texts), images))
    return slides
