import os
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app import core, db

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ["SECRET_KEY"],
    https_only=os.environ.get("HTTPS_ONLY", "1") == "1",
    same_site="lax",
    max_age=30 * 24 * 3600,
)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def current_user(request: Request, conn=Depends(get_conn)) -> int:
    user_id = request.session.get("user_id")
    # Vérifié à chaque requête : un accès supprimé avec manage.py est coupé immédiatement.
    if not user_id or not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
        request.session.clear()
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user_id


def get_analysis(conn, analysis_id: int, user_id: int):
    # Toujours filtrer par user_id : chacun ne voit que ses propres analyses.
    row = conn.execute("SELECT * FROM analyses WHERE id = ? AND user_id = ?", (analysis_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    return row


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html")


@app.post("/login")
def login(request: Request, name: str = Form(...), password: str = Form(...), conn=Depends(get_conn)):
    user_id = db.check_login(conn, name.strip(), password.strip())
    if user_id is None:
        return templates.TemplateResponse(request, "login.html", {"error": "Identifiant ou mot de passe incorrect.",
                                                                  "name": name}, status_code=401)
    request.session.clear()
    request.session.update(user_id=user_id, name=name.strip())
    return redirect("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


def load_history(conn, user_id: int):
    return conn.execute(
        "SELECT id, created_at, company, title, rewritten_cv != '' AS done FROM analyses "
        "WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()


@app.get("/")
def index(request: Request, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return templates.TemplateResponse(request, "index.html", {"history": load_history(conn, user_id), "form": {}})


@app.post("/analyses")
async def create_analysis(
    request: Request,
    company: str = Form(""), title: str = Form(""), description: str = Form(""),
    keywords: str = Form(""), link: str = Form(""), cv_text: str = Form(""),
    cv_file: UploadFile | None = File(None),
    user_id: int = Depends(current_user), conn=Depends(get_conn),
):
    form = dict(company=company, title=title, description=description, keywords=keywords, link=link, cv_text=cv_text)
    error = None
    if cv_file and cv_file.filename:
        data = await cv_file.read(core.MAX_UPLOAD_BYTES + 1)
        if len(data) > core.MAX_UPLOAD_BYTES:
            error = "Fichier trop lourd (5 Mo maximum)."
        else:
            try:
                cv_text = core.extract_cv_text(cv_file.filename, data)
            except ValueError as e:
                error = str(e)
            except Exception:
                error = "Impossible de lire ce fichier. Essaie de coller le texte du CV à la place."
    if not error and not cv_text.strip():
        error = "Ajoute ton CV : un fichier ou le texte collé. (Un PDF scanné en image ne contient pas de texte.)"
    if not error and not description.strip() and not keywords.strip():
        error = "Renseigne au moins la description de l'offre ou ses mots-clés."
    if error:
        return templates.TemplateResponse(request, "index.html", {"error": error, "form": form,
                                                                  "history": load_history(conn, user_id)},
                                          status_code=400)
    with conn:
        cur = conn.execute(
            "INSERT INTO analyses (user_id, company, title, description, keywords, link, cv_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, company.strip(), title.strip(), description.strip(), keywords.strip(), link.strip(),
             cv_text.strip()))
    return redirect(f"/analyses/{cur.lastrowid}")


@app.get("/analyses/{analysis_id}")
def show_analysis(request: Request, analysis_id: int, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    a = get_analysis(conn, analysis_id, user_id)
    keywords = core.parse_keywords(a["keywords"])
    auto_keywords = not keywords
    if auto_keywords:
        keywords = core.extract_keywords_fallback(a["description"])
    before = core.score(keywords, a["cv_text"])
    after = core.score(keywords, a["rewritten_cv"]) if a["rewritten_cv"] else None
    prompt = core.build_prompt(dict(a), a["cv_text"], keywords, before[2])
    return templates.TemplateResponse(request, "analysis.html", {
        "a": a, "keywords": keywords, "auto_keywords": auto_keywords,
        "before": before, "after": after, "prompt": prompt,
    })


@app.post("/analyses/{analysis_id}/cv")
def update_cv(analysis_id: int, cv_text: str = Form(...), user_id: int = Depends(current_user),
              conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    with conn:
        conn.execute("UPDATE analyses SET cv_text = ? WHERE id = ? AND user_id = ?",
                     (cv_text.strip(), analysis_id, user_id))
    return redirect(f"/analyses/{analysis_id}")


@app.post("/analyses/{analysis_id}/result")
def save_result(analysis_id: int, ai_response: str = Form(...), user_id: int = Depends(current_user),
                conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    rewritten, notes = core.parse_ai_response(ai_response)
    with conn:
        conn.execute("UPDATE analyses SET rewritten_cv = ?, ai_notes = ? WHERE id = ? AND user_id = ?",
                     (rewritten, notes, analysis_id, user_id))
    return redirect(f"/analyses/{analysis_id}#resultat")


@app.post("/analyses/{analysis_id}/delete")
def delete_analysis(analysis_id: int, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    with conn:
        conn.execute("DELETE FROM analyses WHERE id = ? AND user_id = ?", (analysis_id, user_id))
    return redirect("/")


@app.post("/analyses/delete-all")
def delete_all(user_id: int = Depends(current_user), conn=Depends(get_conn)):
    with conn:
        conn.execute("DELETE FROM analyses WHERE user_id = ?", (user_id,))
    return redirect("/")
