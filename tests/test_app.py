import io
import os

import pytest

os.environ.setdefault("SECRET_KEY", "test")
os.environ["HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import core, db  # noqa: E402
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


def test_prompt_contains_offer_cv_and_marker():
    p = core.build_prompt({"company": "ACME", "title": "Dev"}, "MON CV", ["Python"], ["Python"])
    assert "ACME" in p and "MON CV" in p and core.NOTES_MARKER in p and "N'invente RIEN" in p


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
    (tmp_path / "cv.txt").write_text("Analyste de données\nRequêtes SQL et Python", encoding="utf-8")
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
