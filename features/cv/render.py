"""Turn a CV into matching DOCX and PDF files. Needs neither MS Word nor LibreOffice."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from fpdf import FPDF

from .schema import CV

Color = tuple[int, int, int]
BLACK: Color = (0, 0, 0)
ACCENT: Color = (31, 78, 121)
GREY: Color = (90, 90, 90)
MARGIN_MM = 18
PAGE_WIDTH_MM = 210


# --- One layout, shared by both formats -----------------------------------------------------


@dataclass
class Entry:
    title: str = ""  # bold, left
    right: str = ""  # dates, right
    subtitle: str = ""  # italic
    label: str = ""  # bold text in front of `text`
    text: str = ""
    bullets: list[str] = field(default_factory=list)


@dataclass
class Section:
    heading: str
    entries: list[Entry]


def _join(*parts: str, separator: str = " – ") -> str:
    return separator.join(p for p in parts if p)


def contact_line(cv: CV) -> str:
    p = cv.personal
    return _join(p.email, p.phone, p.location, p.linkedin, p.github, separator="  |  ")


def build_sections(cv: CV) -> list[Section]:
    summary = [Entry(text=cv.personal.summary)] if cv.personal.summary else []
    experience = [
        Entry(e.role, _join(e.start, e.end), e.company, bullets=e.bullets) for e in cv.experience
    ]
    projects = [
        Entry(p.name, subtitle=", ".join(p.tech), text=_join(p.description, p.link, separator="\n"))
        for p in cv.projects
    ]
    education = [
        Entry(e.degree, _join(e.start, e.end), _join(e.institute, e.grade, separator="  |  "))
        for e in cv.education
    ]
    skills = [Entry(label=f"{name}:", text=", ".join(items)) for name, items in cv.skills.items()]
    sections = [
        Section("Summary", summary),
        Section("Experience", experience),
        Section("Projects", projects),
        Section("Education", education),
        Section("Skills", skills),
        Section("Certifications", [Entry(bullets=cv.certifications)] if cv.certifications else []),
        Section("Achievements", [Entry(bullets=cv.achievements)] if cv.achievements else []),
    ]
    return [s for s in sections if s.entries]


# --- DOCX -----------------------------------------------------------------------------------


def _write(
    p: Paragraph, text: str, *, size: float | None = None, bold: bool = False,
    italic: bool = False, color: Color | None = None,
) -> None:
    run = p.add_run(text)
    run.bold, run.italic = bold, italic
    run.font.name = "Calibri"  # explicit, because the heading style has its own font
    if size:
        run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor(*color)


def _bottom_border(p: Paragraph) -> None:
    """python-docx has no API for paragraph borders, so add the XML directly."""
    borders, bottom = OxmlElement("w:pBdr"), OxmlElement("w:bottom")
    for key, value in {"val": "single", "sz": "6", "space": "1", "color": "%02X%02X%02X" % ACCENT}.items():
        bottom.set(qn(f"w:{key}"), value)
    borders.append(bottom)
    # Word is strict about element order: the border comes before spacing, tabs and so on.
    p._p.get_or_add_pPr().insert_element_before(
        borders, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:rPr")


def render_docx(cv: CV, path: Path) -> None:
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(PAGE_WIDTH_MM), Mm(297)
    page.left_margin = page.right_margin = Mm(MARGIN_MM)
    page.top_margin = page.bottom_margin = Mm(15)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.core_properties.title = f"{cv.personal.name} CV".strip()
    doc.core_properties.author = cv.personal.name

    def paragraph(before: float = 0, after: float = 0, *, keep: bool = False, style: str = "Normal") -> Paragraph:
        p = doc.add_paragraph(style=style)
        layout = p.paragraph_format
        layout.space_before, layout.space_after, layout.line_spacing = Pt(before), Pt(after), 1.05
        layout.keep_with_next = keep
        return p

    p = paragraph(after=2)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _write(p, cv.personal.name or "Your Name", size=22, bold=True, color=ACCENT)
    if contact := contact_line(cv):
        p = paragraph(after=4)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _write(p, contact, size=9.5, color=GREY)

    for section in build_sections(cv):
        # A real heading style, so Word's navigation and applicant-tracking systems see it.
        p = paragraph(before=10, after=4, keep=True, style="Heading 1")
        _write(p, section.heading.upper(), size=12, bold=True, color=ACCENT)
        _bottom_border(p)
        for number, entry in enumerate(section.entries):
            if entry.title:
                more = bool(entry.subtitle or entry.text or entry.bullets)
                p = paragraph(before=5 if number else 0, keep=more)
                p.paragraph_format.tab_stops.add_tab_stop(
                    Mm(PAGE_WIDTH_MM - 2 * MARGIN_MM), WD_TAB_ALIGNMENT.RIGHT)
                _write(p, entry.title, size=11, bold=True)
                if entry.right:
                    _write(p, f"\t{entry.right}", size=9.5, color=GREY)
            if entry.subtitle:
                p = paragraph(keep=bool(entry.text or entry.bullets))
                _write(p, entry.subtitle, italic=True, color=GREY)
            if entry.text:
                p = paragraph(after=1)
                if entry.label:
                    _write(p, f"{entry.label} ", bold=True)
                _write(p, entry.text)
            for bullet in entry.bullets:
                _write(paragraph(after=1, style="List Bullet"), bullet)
    doc.save(str(path))


# --- PDF ------------------------------------------------------------------------------------

LINE = 0.46  # line height in mm per point of font size
BODY = 10.5


class _Pdf(FPDF):
    """A4 page with embedded Calibri (or Arial), so accented and Cyrillic names print."""

    def __init__(self) -> None:
        super().__init__(format="A4")
        self.set_margins(MARGIN_MM, 15, MARGIN_MM)
        self.set_auto_page_break(True, margin=15)
        self.face = "helvetica"  # built into PDF, but limited to Western characters
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for family, files in {
            "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf"),
            "arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf"),
        }.items():
            if all((fonts / f).is_file() for f in files):
                for style, file in zip(("", "B", "I"), files):
                    self.add_font(family, style, str(fonts / file))
                self.face = family
                break

    def clean(self, text: str) -> str:
        if self.face != "helvetica":
            return text
        for fancy, plain in {"–": "-", "—": "-", "’": "'", "“": '"', "”": '"', "•": "\u00b7"}.items():
            text = text.replace(fancy, plain)
        return text.encode("latin-1", "replace").decode("latin-1")

    def style(self, size: float = BODY, weight: str = "", color: Color = BLACK) -> None:
        self.set_font(self.face, weight, size)
        self.set_text_color(*color)

    def put(
        self, text: str, size: float = BODY, weight: str = "", color: Color = BLACK, *,
        align: str = "L", width: float = 0, indent: float = 0,
    ) -> None:
        """A wrapped paragraph; the cursor ends at the start of the next line."""
        self.style(size, weight, color)
        self.set_x(self.l_margin + indent)
        self.multi_cell(width, size * LINE, self.clean(text), align=align, new_x="LMARGIN", new_y="NEXT")

    def need(self, height: float) -> None:
        """Start a new page unless this much room is left."""
        if self.will_page_break(height):
            self.add_page()

    def title_row(self, entry: Entry) -> None:
        """Title left, dates right; a long title wraps before it reaches the dates."""
        self.need(22)
        top, page = self.get_y(), self.page
        self.style(9.5)
        date_width = self.get_string_width(self.clean(entry.right)) + 4 if entry.right else 0
        self.put(entry.title, 11, "B", width=self.epw - date_width)
        if entry.right and self.page == page:
            # Written after the title, so programs that read the PDF's text get them in order.
            bottom = self.get_y()
            self.style(9.5, "", GREY)
            self.set_xy(self.w - self.r_margin - date_width, top)
            self.cell(date_width, 11 * LINE, self.clean(entry.right), align="R")
            self.set_xy(self.l_margin, bottom)

    def labelled(self, label: str, text: str) -> None:
        self.set_x(self.l_margin)
        self.style(BODY, "B")
        self.write(BODY * LINE, self.clean(f"{label} "))
        self.style()
        self.write(BODY * LINE, self.clean(text))
        self.ln(BODY * LINE + 0.4)

    def bullet(self, text: str) -> None:
        self.need(BODY * LINE)  # keep the dot and its text on the same page
        self.style()
        top = self.get_y()
        self.set_x(self.l_margin + 2)
        self.cell(4, BODY * LINE, self.clean("•"))
        self.set_y(top)
        self.put(text, indent=6)
        self.ln(0.4)


def render_pdf(cv: CV, path: Path) -> None:
    pdf = _Pdf()
    pdf.set_title(f"{cv.personal.name} CV".strip())
    pdf.set_author(cv.personal.name)
    pdf.set_draw_color(*ACCENT)
    pdf.set_line_width(0.25)
    pdf.add_page()
    pdf.put(cv.personal.name or "Your Name", 22, "B", ACCENT, align="C")
    if contact := contact_line(cv):
        pdf.ln(0.8)
        pdf.put(contact, 9.5, color=GREY, align="C")

    for section in build_sections(cv):
        pdf.ln(3.5)
        pdf.need(24)  # don't strand a heading at the bottom of a page
        pdf.put(section.heading.upper(), 12, "B", ACCENT)
        pdf.line(pdf.l_margin, pdf.get_y() + 0.5, pdf.w - pdf.r_margin, pdf.get_y() + 0.5)
        pdf.ln(2)
        for number, entry in enumerate(section.entries):
            if entry.title:
                pdf.ln(1.8 if number else 0)
                pdf.title_row(entry)
            if entry.subtitle:
                pdf.put(entry.subtitle, BODY, "I", GREY)
            if entry.label:
                pdf.labelled(entry.label, entry.text)
            elif entry.text:
                pdf.put(entry.text)
            for bullet in entry.bullets:
                pdf.bullet(bullet)
    pdf.output(str(path))


# --- Both -----------------------------------------------------------------------------------


@dataclass
class RenderResult:
    docx: Path
    pdf: Path
    problems: list[str] = field(default_factory=list)


def render_all(cv: CV, output_dir: Path) -> RenderResult:
    """Write CV.docx and CV.pdf. A file open in Word or Acrobat is reported, not fatal."""
    output_dir.mkdir(parents=True, exist_ok=True)
    result = RenderResult(output_dir / "CV.docx", output_dir / "CV.pdf")
    jobs: list[tuple[Path, Callable[[CV, Path], None]]] = [
        (result.docx, render_docx),
        (result.pdf, render_pdf),
    ]
    for target, render in jobs:
        temp = target.with_name(f"new-{target.name}")
        try:
            render(cv, temp)
            os.replace(temp, target)
        except PermissionError:
            temp.unlink(missing_ok=True)
            result.problems.append(
                f"{target.name} is open in another program, so it was not updated. "
                "Close it, then press 'Try again'.")
    return result
