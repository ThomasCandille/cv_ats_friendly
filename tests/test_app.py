import io
import os
import shutil

import pytest

os.environ.setdefault("SECRET_KEY", "test")
os.environ["HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import core, db, export  # noqa: E402
from app.main import app  # noqa: E402


# --- Logique de score -------------------------------------------------------

def test_keyword_match_ignores_case_accents_and_respects_word_boundaries():
    text = core.normalize("J'ai piloté la Gestion de projet et l'équipe SQL, Java.")
    assert core.keyword_in("gestion de projet", text)
    assert core.keyword_in("Equipe", text)
    assert core.keyword_in("pilote", text)
    assert not core.keyword_in("javascript", text)
    assert not core.keyword_in("SQ", text)


def test_keyword_match_handles_symbols_and_line_breaks():
    text = core.normalize("Langages : C++, C#\nGestion\nde projet")
    assert core.keyword_in("C++", text)
    assert core.keyword_in("c#", text)
    assert core.keyword_in("gestion de projet", text)
    assert not core.keyword_in("C", core.normalize("C++"))


def test_score():
    assert core.score(["Python", "SQL", "Docker", "Excel"], "Python et SQL") == (50, ["Python", "SQL"], ["Docker", "Excel"])
    assert core.score([], "x") == (0, [], [])


def test_parse_keywords_dedupes_and_splits():
    assert core.parse_keywords("Python, python ;SQL\n Gestion  de projet,,") == ["Python", "SQL", "Gestion de projet"]


def test_fallback_keywords_skip_stopwords():
    kws = core.extract_keywords_fallback("Nous recherchons un développeur Python. Python et Django. Django REST, Python.")
    assert "python" in kws and "django" in kws
    assert "nous" not in kws


def test_parse_ai_response_splits_notes_and_strips_fences():
    cv, notes = core.parse_ai_response("```\nPROFIL\nDev\n=== MOTS-CLÉS NON INTÉGRÉS ===\n- Kubernetes : absent\n```")
    assert cv == "PROFIL\nDev"
    assert notes == "- Kubernetes : absent"
    assert core.parse_ai_response("juste un CV") == ("juste un CV", "")
    assert core.parse_ai_response("CV\n=== MOTS-CLES NON INTEGRES ===\nx")[1] == "x"


@pytest.mark.parametrize("marker", ["**=== MOTS-CLÉS NON INTÉGRÉS ===**", "## Mots-clés non intégrés :",
                                    "Mots-clés non intégrés", "### Mot-clé non intégré"])
def test_parse_ai_response_tolerates_decorated_markers(marker):
    cv, notes = core.parse_ai_response(f"PROFIL\nAnalyste SQL\n\n{marker}\n- Python : absent du CV")
    assert cv == "PROFIL\nAnalyste SQL"
    assert "Python" not in cv and "Python" in notes


def test_prompt_contains_offer_cv_and_ats_format():
    p = core.build_prompt({"company": "ACME", "title": "Dev"}, "MON CV {{POSTE}}", ["Python"], ["Python"])
    assert "Entreprise : ACME" in p and "Poste : Dev" in p and p.endswith("MON CV {{POSTE}}")
    assert "N'invente RIEN" in p and "===== CV_TEXTE =====" in p and "===== MOTS_CLES_NON_INTEGRES =====" in p
    assert "{{" not in p.replace("MON CV {{POSTE}}", "")


def test_parse_three_block_response_ignores_html():
    reply = """Voici ton CV :
**===== CV_TEXTE =====**
```
JEAN DUPONT
PROFIL
Analyste SQL
```
===== FIN_CV_TEXTE =====

===== CV_PDF_HTML =====
```html
<!DOCTYPE html><html lang="fr"><body><p>Kubernetes</p></body></html>
```
===== FIN_CV_PDF_HTML =====

## ===== MOTS_CLES_NON_INTEGRES =====
- Kubernetes : absent du CV
===== FIN_MOTS_CLES_NON_INTEGRES ====="""
    cv, notes = core.parse_ai_response(reply)
    assert cv == "JEAN DUPONT\nPROFIL\nAnalyste SQL"
    assert notes == "- Kubernetes : absent du CV"
    assert core.score(["Kubernetes", "SQL"], cv)[0] == 50  # le HTML n'est pas compté


def test_extract_docx():
    from docx import Document
    buf = io.BytesIO()
    d = Document()
    d.add_paragraph("Expérience Python")
    d.add_table(rows=1, cols=2).rows[0].cells[1].text = "Compétences : SQL"
    d.save(buf)
    assert core.extract_cv_text("cv.docx", buf.getvalue()).splitlines() == ["Expérience Python", "", "Compétences : SQL"]
    with pytest.raises(ValueError):
        core.extract_cv_text("cv.odt", b"")


# --- Parcours web et isolation entre utilisateurs ---------------------------

@pytest.fixture
def users(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    conn = db.connect()
    pw = {name: db.add_user(conn, name) for name in ("alice", "bob")}
    conn.close()
    return pw


def login(name, password):
    c = TestClient(app)
    r = c.post("/login", data={"name": name, "password": password}, follow_redirects=False)
    assert r.status_code == 303
    return c


def test_requires_login(users):
    r = TestClient(app).get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert TestClient(app).post("/login", data={"name": "alice", "password": "faux"}).status_code == 401


def test_full_flow_and_isolation(users):
    alice = login("alice", users["alice"])
    r = alice.post("/analyses", data={"title": "Data analyst", "company": "ACME", "keywords": "Python, SQL, Tableau",
                                      "cv_text": "Analyste : Python au quotidien."}, follow_redirects=False)
    url = r.headers["location"]
    page = alice.get(url).text
    assert "33 %" in page and "Copier le prompt" in page

    alice.post(url + "/result", data={"ai_response": "Python, SQL, Tableau\n=== MOTS-CLÉS NON INTÉGRÉS ===\nrien"})
    page = alice.get(url).text
    assert "33 % → 100 %" in page

    bob = login("bob", users["bob"])
    assert bob.get(url).status_code == 404
    assert bob.post(url + "/delete").status_code == 404
    bob.post("/analyses/delete-all")
    assert alice.get(url).status_code == 200

    alice.post(url + "/delete")
    assert alice.get(url).status_code == 404


def test_form_errors(users):
    alice = login("alice", users["alice"])
    assert alice.post("/analyses", data={"keywords": "Python"}).status_code == 400
    r = alice.post("/analyses", data={"keywords": "x"}, files={"cv_file": ("cv.odt", b"abc")})
    assert r.status_code == 400 and "Format non supporté" in r.text


def test_pdf_upload(users, tmp_path):
    import shutil
    import subprocess
    if not shutil.which("soffice"):
        pytest.skip("LibreOffice absent : impossible de fabriquer un PDF de test")
    (tmp_path / "cv.txt").write_text("Analyste de données chez Acme depuis 2021\nRequêtes SQL et Python au quotidien\n"
                                     "Création de tableaux de bord pour la direction", encoding="utf-8")
    subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(tmp_path), str(tmp_path / "cv.txt")],
                   check=True, capture_output=True, timeout=120)
    pdf = (tmp_path / "cv.pdf").read_bytes()
    assert "Requêtes SQL et Python" in core.extract_cv_text("cv.pdf", pdf)

    alice = login("alice", users["alice"])
    r = alice.post("/analyses", data={"keywords": "SQL, Python, Tableau"}, files={"cv_file": ("cv.pdf", pdf)})
    assert r.status_code == 200 and "67 %" in r.text


def test_removed_user_is_logged_out_and_reset_password(users):
    alice = login("alice", users["alice"])
    conn = db.connect()
    new_pw = db.reset_password(conn, "alice")
    assert db.check_login(conn, "alice", users["alice"]) is None and db.check_login(conn, "alice", new_pw)
    assert db.reset_password(conn, "inconnu") is None
    with conn:
        conn.execute("DELETE FROM users WHERE name = 'alice'")
    conn.close()
    r = alice.post("/analyses", data={"keywords": "x", "cv_text": "y"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


# --- V2 : sécurité, sauvegarde, lettre, export, API ---------------------------

def make_analysis(client, **extra):
    data = {"title": "Data analyst", "company": "Éco & Cie", "keywords": "Python, SQL", "cv_text": "Analyste Python"}
    r = client.post("/analyses", data={**data, **extra}, follow_redirects=False)
    return r.headers["location"]


def test_reset_password_logs_out_open_session(users):
    alice = login("alice", users["alice"])
    assert alice.get("/", follow_redirects=False).status_code == 200
    conn = db.connect()
    db.reset_password(conn, "alice")
    conn.close()
    r = alice.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_v1_database_is_migrated(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "v1.db"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA)  # SCHEMA est resté celui de la V1 : cover_letter n'arrive que par migration
    old.execute("INSERT INTO users (name, salt, password_hash) VALUES ('v1', x'00', x'00')")
    old.execute("INSERT INTO analyses (user_id, title) VALUES (1, 'ancien')")
    old.commit()
    assert "cover_letter" not in {r[1] for r in old.execute("PRAGMA table_info(analyses)")}
    old.close()
    monkeypatch.setenv("DATABASE_PATH", str(path))
    conn = db.connect()
    assert conn.execute("SELECT title, cover_letter, why_company FROM analyses").fetchone()[:] == ("ancien", "", "")


def test_backup_copies_and_prunes(users):
    conn = db.connect()
    paths = [db.backup(conn, keep=2) for _ in range(3)]
    assert not paths[0].exists() and paths[1].exists() and paths[2].exists()
    import sqlite3
    copy = sqlite3.connect(paths[2])
    assert copy.execute("SELECT count(*) FROM users").fetchone()[0] == 2


def test_oversized_body_rejected_before_reading(users):
    alice = login("alice", users["alice"])
    big = b"x" * (core.MAX_UPLOAD_BYTES + 2 * 1024 * 1024)
    r = alice.post("/analyses", data={"keywords": "x"}, files={"cv_file": ("cv.txt", big)})
    assert r.status_code == 413


def test_404_page_is_friendly(users):
    alice = login("alice", users["alice"])
    r = alice.get("/analyses/9999")
    assert r.status_code == 404 and "Page introuvable" in r.text
    assert TestClient(app).get("/nimporte-quoi").status_code == 404


def test_letter_and_exports(users):
    alice = login("alice", users["alice"])
    url = make_analysis(alice)
    assert alice.get(url + "/export/cv.docx").status_code == 404  # rien à exporter encore

    cv = "PROFIL\nAnalyste de données – 5 ans\n\nCOMPÉTENCES\n- Python\n- SQL"
    alice.post(url + "/result", data={"ai_response": cv})
    alice.post(url + "/letter", data={"ai_response": "```\nObjet : candidature\nMadame, Monsieur,\n```"})
    page = alice.get(url).text
    assert "Télécharger en Word" in page and 'readonly>Objet : candidature\nMadame, Monsieur,</textarea>' in page

    r = alice.get(url + "/export/cv.docx")
    assert r.headers["content-disposition"] == 'attachment; filename="cv-data-analyst-eco-cie.docx"'
    lines = core.extract_cv_text("x.docx", r.content).splitlines()
    assert "Analyste de données – 5 ans" in lines and "Python" in lines

    r = alice.get(url + "/export/cv.pdf")
    assert r.headers["content-type"] == "application/pdf"
    assert "Analyste de données – 5 ans" in core.extract_cv_text("x.pdf", r.content)
    assert "Madame, Monsieur," in core.extract_cv_text("x.pdf", alice.get(url + "/export/lettre.pdf").content)
    assert alice.get(url + "/export/cv.exe").status_code == 404

    bob = login("bob", users["bob"])
    assert bob.get(url + "/export/cv.pdf").status_code == 404
    assert bob.post(url + "/letter", data={"ai_response": "x"}).status_code == 404


# --- Profil personnel ----------------------------------------------------------

def test_profile_is_saved_isolated_and_injected_in_prompts(users):
    alice = login("alice", users["alice"])
    assert "Mon profil" in alice.get("/profil").text
    alice.post("/profil", data={"motivations": "J'adore transmettre", "sample": "Bonjour à tous !",
                                "avoid": "dynamique et rigoureux", "tone": "x" * 6000})
    page = alice.get("/profil?saved=1").text
    assert "J&#39;adore transmettre" in page and "Profil enregistré" in page
    conn = db.connect()
    alice_id = conn.execute("SELECT id FROM users WHERE name = 'alice'").fetchone()[0]
    assert len(db.get_profile(conn, alice_id)["tone"]) == db.PROFILE_MAX_CHARS

    url = make_analysis(alice, why_company="J'utilise votre appli tous les jours")
    page = alice.get(url).text
    cv_prompt, letter_prompt = page.split('id="prompt"')[1], page.split('id="letter_prompt"')[1].split("</textarea>")[0]
    assert "PROFIL PERSONNEL" in cv_prompt and "PAS une source de faits" in cv_prompt
    assert "J&#39;utilise votre appli tous les jours" in letter_prompt and "J&#39;adore transmettre" in letter_prompt
    assert "💡 Remplis" not in page  # l'invitation à remplir le profil disparaît

    bob = login("bob", users["bob"])
    assert bob.get("/profil").text.count("J&#39;adore transmettre") == 0
    bob_url = make_analysis(bob)
    assert "PROFIL PERSONNEL" not in bob.get(bob_url).text and "💡 Remplis" in bob.get(bob_url).text

    with conn:
        conn.execute("DELETE FROM users WHERE id = ?", (alice_id,))
    assert conn.execute("SELECT count(*) FROM profiles").fetchone()[0] == 0  # supprimé avec l'accès


def test_empty_profile_adds_nothing():
    assert core.build_prompt({}, "CV", [], [], {"motivations": "  ", "tone": ""}) == core.build_prompt({}, "CV", [], [])



# --- CV scannés ----------------------------------------------------------------

def image_only_pdf() -> bytes:
    """PDF sans couche texte : une image de texte, comme un CV scanné."""
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (1700, 900), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(export.FONT_DIR / "LiberationSans-Regular.ttf"), 64)
    for i, line in enumerate(["Analyste de donnees", "Python et SQL au quotidien", "Tableaux de bord"]):
        draw.text((80, 120 + i * 200), line, fill="black", font=font)
    buf = io.BytesIO()
    image.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def test_scanned_pdf_points_to_extract_prompt(users):
    alice = login("alice", users["alice"])
    r = alice.post("/analyses", data={"keywords": "Python"}, files={"cv_file": ("cv.pdf", image_only_pdf())})
    assert r.status_code == 400 and "Ton CV est une image ou un scan ?" in r.text


def test_extract_prompt_is_offered(users):
    page = login("alice", users["alice"]).get("/").text
    assert "Recopie intégralement son texte" in page and "OCR" not in page


def test_ai_links_copy_prompt_and_open_ai(users):
    alice = login("alice", users["alice"])
    url = make_analysis(alice)
    page = alice.get(url).text
    for target in ("prompt", "letter_prompt"):
        assert f'href="https://claude.ai/new" target="_blank" rel="noopener noreferrer"\n     data-copy="{target}"' in page
    assert page.count("https://chatgpt.com/") == 2 and "chat.mistral.ai" in page and "gemini.google.com" in page
    assert 'data-copy="extract_prompt">Claude' in alice.get("/").text
    assert "?q=" not in page  # le CV ne passe jamais dans une adresse


# --- Mise en page des exports -----------------------------------------------------

def test_cv_layout_recognises_template_structure():
    text = ("Camille MARTIN\nChargée de projet\nLyon | camille@example.com\n\nEXPÉRIENCE PROFESSIONNELLE\n"
            "Développeuse web | 04/2024 – aujourd'hui\nACME – Lyon\n• Développer des composants React\n"
            "- Automatiser des tâches\nBDE IIMPACT\n\nCOMPÉTENCES\nOutils : Prisma, Git")
    assert export.layout(text) == [
        ("name", "Camille MARTIN"), ("subtitle", "Chargée de projet"), ("contact", "Lyon | camille@example.com"),
        ("blank",), ("heading", "EXPÉRIENCE PROFESSIONNELLE"),
        ("entry", "Développeuse web", "04/2024 – aujourd'hui"), ("sub", "ACME – Lyon"),
        ("bullet", "Développer des composants React"), ("bullet", "Automatiser des tâches"),
        ("text", "BDE IIMPACT"),  # en majuscules mais pas un titre de section standard
        ("blank",), ("heading", "COMPÉTENCES"), ("field", "Outils", "Prisma, Git"),
    ]


def test_cv_pdf_keeps_reading_order_and_letter_stays_plain():
    cv = "Camille MARTIN\n\nEXPÉRIENCE PROFESSIONNELLE\nDéveloppeuse web | 04/2024 – 07/2024\nACME – Lyon\n• React"
    lines = core.extract_cv_text("x.pdf", export.to_pdf(cv)).splitlines()
    assert lines == ["Camille MARTIN", "EXPÉRIENCE PROFESSIONNELLE", "Développeuse web 04/2024 – 07/2024",
                     "ACME – Lyon", "• React"]
    assert "Développeuse web" in core.extract_cv_text("x.docx", export.to_docx(cv))
    letter = core.extract_cv_text("x.pdf", export.to_pdf("Objet : candidature\nMadame,", cv=False))
    assert letter.splitlines() == ["Objet : candidature", "Madame,"]


def test_tutorial_opens_on_home_only(users):
    alice = login("alice", users["alice"])
    home = alice.get("/").text
    assert 'id="tutorial"' in home and 'data-auto="1"' in home and "Remplis ton profil" in home
    profile = alice.get("/profil").text
    assert 'id="tutorial"' in profile and 'data-auto="1"' not in profile  # le bouton « Guide » reste disponible
    assert 'id="tutorial"' not in TestClient(app).get("/login").text
