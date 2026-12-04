"""Export du CV réécrit et de la lettre en .docx et PDF : une colonne, sans tableau, lisible par les ATS.

Le CV texte suit le format demandé par le prompt (app/prompt_cv_ats.txt) :
    Prénom NOM / poste visé / coordonnées séparées par « | »
    TITRE DE SECTION
    Intitulé | MM/AAAA – MM/AAAA
    Entreprise – Ville
    • puce
`layout()` le découpe en blocs typés, que `to_docx()` et `to_pdf()` mettent en page de la même façon.
"""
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
FONT_DIR = Path(os.environ.get("FONT_DIR", "/usr/share/fonts/truetype/liberation"))
ACCENT = (31, 58, 95)  # bleu nuit sobre, pour le nom et les titres de section
GREY = (85, 85, 85)

_BULLET = re.compile(r"^[-•*–◦▪]\s+")
_ENTRY = re.compile(r"^(.+?)\s+\|\s+([^|]{4,40})$")  # « Intitulé | 09/2022 – aujourd'hui »
_FIELD = re.compile(r"^([^:|]{2,40}?)\s*:\s+(.+)$")  # « Techniques : React, SQL »
_DATES_ONLY = re.compile(r"^[\d/]{4,7}\s*[–-]\s*(?:[\d/]{4,7}|aujourd.hui|présent|en cours)$", re.I)


def _is_heading(line: str) -> bool:
    return normalize(line.rstrip(" :")) in _SECTIONS


def layout(text: str) -> list[tuple]:
    """Blocs typés : name, subtitle, contact, heading, entry(titre, dates), sub, bullet, field(label, valeur), text, blank."""
    blocks, in_header, after_entry, seen_name = [], True, False, False
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            blocks.append(("blank",))
            continue
        if _is_heading(s):
            in_header, after_entry = False, False
            blocks.append(("heading", s.rstrip(" :").upper()))
            continue
        if in_header:  # avant la première section : nom, poste visé, coordonnées
            if not seen_name:
                seen_name = True
                blocks.append(("name", s))
            elif "|" in s or "@" in s:
                blocks.append(("contact", s))
            else:
                blocks.append(("subtitle", s))
            continue
        if _BULLET.match(s):
            blocks.append(("bullet", _BULLET.sub("", s)))
            continue
        m = _ENTRY.match(s)
        if m and re.search(r"\d{4}|aujourd", m.group(2)):
            blocks.append(("entry", m.group(1), m.group(2)))
            after_entry = True
            continue
        if after_entry or _DATES_ONLY.match(s):
            blocks.append(("sub", s))
            after_entry = False
            continue
        m = _FIELD.match(s)
        if m and len(m.group(1).split()) <= 4:
            blocks.append(("field", m.group(1), m.group(2)))
        else:
            blocks.append(("text", s))
    return blocks


def filename(kind: str, row, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalize(f"{row['title']} {row['company']}")).strip("-")[:60]
    return f"{kind}-{slug or 'document'}.{ext}"


# --- Word -----------------------------------------------------------------------

def _bottom_border(paragraph):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    border = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in {"val": "single", "sz": "6", "space": "1", "color": "999999"}.items():
        bottom.set(qn(f"w:{k}"), v)
    border.append(bottom)
    paragraph._p.get_or_add_pPr().append(border)


def to_docx(text: str, cv: bool = True) -> bytes:
    from docx import Document
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.shared import Cm, Pt, RGBColor
    doc = Document()
    section = doc.sections[0]
    section.page_height, section.page_width = Cm(29.7), Cm(21)
    section.left_margin = section.right_margin = Cm(1.8)
    section.top_margin = section.bottom_margin = Cm(1.6)
    width = section.page_width - section.left_margin - section.right_margin
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(10.5)
    normal.paragraph_format.space_after = Pt(0)
    accent, grey = RGBColor(*ACCENT), RGBColor(*GREY)

    def para(space_before=0):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(space_before)
        return p

    if not cv:
        for line in text.splitlines():
            doc.add_paragraph(line.strip()).paragraph_format.space_after = Pt(6 if not line.strip() else 0)
    else:
        for block in layout(text):
            kind = block[0]
            if kind == "blank":
                continue
            if kind == "name":
                r = para().add_run(block[1])
                r.bold, r.font.size, r.font.color.rgb = True, Pt(20), accent
            elif kind in ("subtitle", "contact"):
                r = para(2).add_run(block[1])
                r.font.size, r.font.color.rgb = Pt(12 if kind == "subtitle" else 9.5), grey
            elif kind == "heading":
                p = para(12)
                p.paragraph_format.space_after = Pt(4)
                r = p.add_run(block[1])
                r.bold, r.font.size, r.font.color.rgb = True, Pt(12), accent
                _bottom_border(p)
            elif kind == "entry":
                p = para(6)
                p.paragraph_format.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
                p.add_run(f"{block[1]} \t{block[2]}").bold = True
            elif kind == "sub":
                r = para().add_run(block[1])
                r.italic, r.font.color.rgb = True, grey
            elif kind == "bullet":
                doc.add_paragraph(block[1], style="List Bullet")
            elif kind == "field":
                p = para(2)
                p.add_run(block[1] + " : ").bold = True
                p.add_run(block[2])
            else:
                para(2).add_run(block[1])
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --- PDF ------------------------------------------------------------------------

def to_pdf(text: str, cv: bool = True) -> bytes:
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(True, margin=16)
    for style, suffix in (("", "Regular"), ("B", "Bold"), ("I", "Italic")):
        pdf.add_font("Sans", style, str(FONT_DIR / f"LiberationSans-{suffix}.ttf"))
    pdf.add_page()
    lm, w = pdf.l_margin, pdf.epw
    h = 5.2

    def font(style="", size=10.5, color=(0, 0, 0)):
        pdf.set_font("Sans", style, size)
        pdf.set_text_color(*color)

    def line(txt, x=None, width=0, align="L"):
        pdf.set_x(lm if x is None else x)
        pdf.multi_cell(width, h, txt, align=align, new_x="LMARGIN", new_y="NEXT")

    if not cv:
        font(size=11)
        for raw in text.splitlines():
            line(raw.strip()) if raw.strip() else pdf.ln(3)
        return bytes(pdf.output())

    for block in layout(text):
        kind = block[0]
        if kind == "blank":
            continue
        if kind == "name":
            font("B", 20, ACCENT)
            pdf.multi_cell(0, 9, block[1], new_x="LMARGIN", new_y="NEXT")
        elif kind == "subtitle":
            font("", 12, GREY)
            line(block[1])
        elif kind == "contact":
            font("", 9.5, GREY)
            pdf.ln(0.5)
            line(block[1])
        elif kind == "heading":
            if pdf.get_y() > pdf.h - pdf.b_margin - 25:  # pas de titre seul en bas de page
                pdf.add_page()
            pdf.ln(4)
            font("B", 12, ACCENT)
            line(block[1])
            pdf.set_draw_color(160, 160, 160)
            pdf.set_line_width(0.3)
            pdf.line(lm + pdf.c_margin, pdf.get_y() + 0.6, lm + w - pdf.c_margin, pdf.get_y() + 0.6)
            pdf.ln(2.5)
        elif kind == "entry":
            if pdf.get_y() > pdf.h - pdf.b_margin - 20:  # intitulé et dates jamais coupés par un saut de page
                pdf.add_page()
            pdf.ln(2)
            font("B")
            y = pdf.get_y()
            date_w = pdf.get_string_width(block[2]) + 1
            # L'intitulé est écrit avant les dates : c'est l'ordre dans lequel un ATS lit le PDF.
            pdf.multi_cell(w - date_w - 4, h, block[1], new_x="LMARGIN", new_y="NEXT")
            after = pdf.get_y()
            pdf.set_xy(lm, y)
            pdf.cell(w, h, block[2], align="R")
            pdf.set_y(after)
        elif kind == "sub":
            font("I", color=GREY)
            line(block[1])
        elif kind == "bullet":
            font()
            pdf.set_x(lm + 2)
            pdf.cell(4, h, "•")
            pdf.multi_cell(0, h, block[1], new_x="LMARGIN", new_y="NEXT")
        elif kind == "field":
            pdf.set_x(lm)
            font("B")
            pdf.write(h, block[1] + " : ")
            font()
            pdf.write(h, block[2])
            pdf.ln(h)
        else:
            font()
            line(block[1])
    return bytes(pdf.output())
