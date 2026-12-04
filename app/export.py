"""Export du CV réécrit et de la lettre en .docx et PDF : une colonne, sans tableau, lisible par les ATS."""
import io
import os
import re
from pathlib import Path

from app.core import normalize

_SECTIONS = {normalize(t) for t in (
    "Profil", "Profil professionnel", "Résumé", "Expérience professionnelle", "Expériences professionnelles",
    "Expérience", "Expériences", "Formation", "Formations", "Diplômes", "Compétences", "Compétences techniques",
    "Langues", "Centres d'intérêt", "Certifications", "Projets", "Bénévolat", "Engagement associatif",
)}
FONT_DIR = Path(os.environ.get("FONT_DIR", "/usr/share/fonts/truetype/dejavu"))


def _kind(line: str) -> str:
    s = line.strip()
    if not s:
        return "blank"
    if s.startswith(("- ", "• ", "* ", "– ")):
        return "bullet"
    title = s.rstrip(" :")
    if normalize(title) in _SECTIONS or (title.isupper() and 3 <= len(title) <= 40):
        return "heading"
    return "text"


def filename(kind: str, row, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalize(f"{row['title']} {row['company']}")).strip("-")[:60]
    return f"{kind}-{slug or 'document'}.{ext}"


def to_docx(text: str) -> bytes:
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    for line in text.splitlines():
        kind, s = _kind(line), line.strip()
        if kind == "heading":
            doc.add_heading(s.rstrip(" :"), level=2)
        elif kind == "bullet":
            doc.add_paragraph(s[2:].strip(), style="List Bullet")
        elif kind == "text":
            doc.add_paragraph(s)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def to_pdf(text: str) -> bytes:
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_font("DejaVu", "", str(FONT_DIR / "DejaVuSans.ttf"))
    pdf.add_font("DejaVu", "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
    pdf.add_page()
    for line in text.splitlines():
        kind, s = _kind(line), line.strip()
        if kind == "blank":
            pdf.ln(2.5)
        elif kind == "heading":
            pdf.ln(2)
            pdf.set_font("DejaVu", "B", 12)
            pdf.multi_cell(0, 6.5, s.rstrip(" :"), new_x="LMARGIN", new_y="NEXT")
        elif kind == "bullet":
            pdf.set_font("DejaVu", "", 10.5)
            pdf.set_x(pdf.l_margin + 4)
            pdf.multi_cell(0, 5.5, "• " + s[2:].strip(), new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.set_font("DejaVu", "", 10.5)
            pdf.multi_cell(0, 5.5, s, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
