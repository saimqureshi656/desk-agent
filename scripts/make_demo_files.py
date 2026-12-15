"""Create ~/DeskAgent_Demo with a messy folder and some nested files for the screen recording.

Run it again to reset the demo: it replaces only files it created itself.
Documents, images and zips are real and can be opened. The .mp4 files are empty stubs.
"""

from __future__ import annotations

import io
import os
import sys
import time
import zipfile
from pathlib import Path

from docx import Document
from fpdf import FPDF
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from features.organize import CATEGORIES, OTHERS  # noqa: E402

DEMO = Path.home() / "DeskAgent_Demo"
MESSY = DEMO / "Messy_Downloads"

# name -> age in days
MESSY_FILES: dict[str, float] = {
    "OS_Assignment_2.pdf": 9, "Invoice_March_2026.pdf": 260, "Ayesha_Khan_CV_old.pdf": 120,
    "Fee_Challan_Fall.pdf": 70, "lecture-07-normalization.pdf": 21, "scan0042.pdf": 33,
    "Research Paper (final).pdf": 45, "bus_ticket.pdf": 3,
    "IMG_20261210_181502.jpg": 6, "IMG_20261211_093344.jpg": 5, "birthday party.jpg": 4,
    "WhatsApp Image 2026-12-09.jpeg": 7, "screenshot_login_bug.png": 2, "profile-photo.jpg": 95,
    "wallpaper_mountains.png": 180, "meme_final_FINAL.jpg": 12,
    "lab_demo_recording.mp4": 8, "VID_20261130_farewell.mp4": 16, "tutorial_git_basics.mp4": 50,
    "project_backup.zip": 28, "fonts-pack.zip": 140, "assignment_submission.zip": 10,
    "dataset_iris.zip": 60,
    "scraper.py": 14, "test1.py": 100, "sort_algorithms.py": 75, "index.html": 41, "style.css": 41,
    "query.sql": 19, "config.json": 55,
    "Cover Letter.docx": 18, "Group Project Proposal.docx": 25, "notes_physics.docx": 88,
    "Untitled document (3).docx": 130,
    "expenses_2026.xlsx": 11, "marks_sheet.xlsx": 36, "attendance.xlsx": 65,
    "todo.txt": 1, "wifi setup.txt": 150, "game_save.dat": 200, "mystery_file": 220,
}
NESTED_FILES: dict[str, float] = {
    "University/Semester 5/DBMS/DBMS_Assignment.pdf": 5,
    "University/Semester 5/DBMS/ER_Diagram_Library.png": 13,
    "University/Semester 5/DBMS/Lecture Notes Week 4.docx": 30,
    "University/Semester 5/AI/AI_Project_Report.docx": 15,
    "University/Semester 4/Networks/CN_Lab_Manual.pdf": 210,
    "Personal/Trips/Hunza_Sunset.jpg": 6,
    "Personal/Documents/Passport_Photo.jpg": 300,
}


def make_pdf(title: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", "B", 20)
    pdf.cell(0, 14, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("helvetica", size=12)
    pdf.multi_cell(0, 7, "Sample file created by DeskAgent's demo script.")
    return bytes(pdf.output())


def make_docx(title: str) -> bytes:
    doc = Document()
    doc.add_heading(title, 0)
    doc.add_paragraph("Sample file created by DeskAgent's demo script.")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def make_image(title: str, kind: str) -> bytes:
    color = tuple(60 + (sum(title.encode()) * k) % 140 for k in (3, 7, 11))
    image = Image.new("RGB", (960, 640), color)
    ImageDraw.Draw(image).text((40, 40), title, fill="white", font_size=36)
    buffer = io.BytesIO()
    image.save(buffer, kind)
    return buffer.getvalue()


def make_zip(title: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", f"{title}: sample archive")
    return buffer.getvalue()


def make_xlsx(title: str) -> bytes:
    """The smallest workbook Excel accepts, which saves a dependency just for the demo."""
    xml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    base = "http://schemas.openxmlformats.org"
    types = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    relation = f"{base}/officeDocument/2006/relationships"
    parts = {
        "[Content_Types].xml":
            f'<Types xmlns="{base}/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{types}.sheet.main+xml"/>'
            f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{types}.worksheet+xml"/></Types>',
        "_rels/.rels":
            f'<Relationships xmlns="{base}/package/2006/relationships">'
            f'<Relationship Id="r1" Type="{relation}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/_rels/workbook.xml.rels":
            f'<Relationships xmlns="{base}/package/2006/relationships">'
            f'<Relationship Id="r1" Type="{relation}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/workbook.xml":
            f'<workbook xmlns="{base}/spreadsheetml/2006/main" xmlns:r="{relation}">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="r1"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml":
            f'<worksheet xmlns="{base}/spreadsheetml/2006/main"><sheetData><row r="1">'
            f'<c r="A1" t="inlineStr"><is><t>{title}</t></is></c></row></sheetData></worksheet>',
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, xml + body)
    return buffer.getvalue()


def content_for(name: str) -> bytes:
    stem, ext = os.path.splitext(name)
    title = stem.replace("_", " ")
    match ext:
        case ".pdf":
            return make_pdf(title)
        case ".docx":
            return make_docx(title)
        case ".xlsx":
            return make_xlsx(title)
        case ".jpg" | ".jpeg":
            return make_image(title, "JPEG")
        case ".png":
            return make_image(title, "PNG")
        case ".zip":
            return make_zip(title)
        case ".mp4":
            return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"  # header only
        case ".py":
            return f'"""{title}"""\n\nprint("Hello from {name}")\n'.encode()
        case ".json":
            return b'{"demo": true}\n'
        case _:
            return f"{title}: sample file created by DeskAgent's demo script.\n".encode()


def write(path: Path, age_days: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content_for(path.name))
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))


def reset_sorted_folders() -> None:
    """Remove our own files from an earlier 'organize' run. Anything else is left alone."""
    for category in (*CATEGORIES, OTHERS):
        folder = MESSY / category
        for name in MESSY_FILES:
            (folder / name).unlink(missing_ok=True)
        try:
            folder.rmdir()  # only works if it is empty
        except OSError:
            pass


def main() -> None:
    reset_sorted_folders()
    for name, age in MESSY_FILES.items():
        write(MESSY / name, age)
    for name, age in NESTED_FILES.items():
        write(DEMO / name, age)
    print(f"Created {len(MESSY_FILES)} files in {MESSY}")
    print(f"Created {len(NESTED_FILES)} files in subfolders of {DEMO}")
    print("If DeskAgent is already running, press 'Reindex' in its sidebar.")


if __name__ == "__main__":
    main()
