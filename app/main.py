import os
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from app import core, db, export

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals["AI_LINKS"] = [
    ("Claude", "https://claude.ai/new"),
    ("ChatGPT", "https://chatgpt.com/"),
    ("Le Chat", "https://chat.mistral.ai/chat"),
    ("Gemini", "https://gemini.google.com/app"),
]
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

MAX_BODY_BYTES = core.MAX_UPLOAD_BYTES + 1024 * 1024  # le fichier + les champs texte du formulaire


@app.middleware("http")
async def limit_body_size(request: Request, call_next):
    # shortcut: se fie à Content-Length (toujours envoyé par les navigateurs) ; un envoi « chunked » sans longueur
    # passe outre, et la vérification après lecture dans create_analysis reste le filet de sécurité.
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY_BYTES:
        return HTMLResponse("Fichier trop lourd (5 Mo maximum).", status_code=413)
    return await call_next(request)


# Ajouté en dernier = exécuté en premier : la session est disponible partout, y compris sur la page 404.
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ["SECRET_KEY"],
    https_only=os.environ.get("HTTPS_ONLY", "1") == "1",
    same_site="lax",
    max_age=30 * 24 * 3600,
)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    return templates.TemplateResponse(request, "404.html", status_code=404)


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def current_user(request: Request, conn=Depends(get_conn)) -> int:
    user_id = request.session.get("user_id")
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone() if user_id else None
    # Vérifié à chaque requête : un accès supprimé ou un mot de passe réinitialisé coupe la session immédiatement.
    if row is None or request.session.get("fp") != db.fingerprint(row["password_hash"]):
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
    user = db.check_login(conn, name.strip(), password.strip())
    if user is None:
        return templates.TemplateResponse(request, "login.html", {"error": "Identifiant ou mot de passe incorrect.",
                                                                  "name": name}, status_code=401)
    request.session.clear()
    request.session.update(user_id=user["id"], name=name.strip(), fp=db.fingerprint(user["password_hash"]))
    return redirect("/")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


def load_history(conn, user_id: int):
    return conn.execute(
        "SELECT id, created_at, company, title, rewritten_cv != '' AS done, cover_letter != '' AS has_letter "
        "FROM analyses WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()


@app.get("/")
def index(request: Request, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return templates.TemplateResponse(request, "index.html", {"history": load_history(conn, user_id), "form": {},
                                                              "extract_prompt": core.EXTRACT_PROMPT})


@app.get("/profil")
def profile_page(request: Request, saved: bool = False, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    return templates.TemplateResponse(request, "profile.html", {
        "profile": db.get_profile(conn, user_id), "saved": saved, "max_chars": db.PROFILE_MAX_CHARS})


@app.post("/profil")
def save_profile(motivations: str = Form(""), strengths: str = Form(""), tone: str = Form(""), sample: str = Form(""),
                 avoid: str = Form(""), user_id: int = Depends(current_user), conn=Depends(get_conn)):
    db.save_profile(conn, user_id, dict(motivations=motivations, strengths=strengths, tone=tone, sample=sample,
                                        avoid=avoid))
    return redirect("/profil?saved=1")


@app.post("/analyses")
async def create_analysis(
    request: Request,
    company: str = Form(""), title: str = Form(""), description: str = Form(""),
    keywords: str = Form(""), link: str = Form(""), cv_text: str = Form(""), why_company: str = Form(""),
    cv_file: UploadFile | None = File(None), ocr: bool = Form(False),
    user_id: int = Depends(current_user), conn=Depends(get_conn),
):
    form = dict(company=company, title=title, description=description, keywords=keywords, link=link, cv_text=cv_text,
                why_company=why_company)
    error = None
    used_ocr = False
    is_pdf = bool(cv_file and cv_file.filename and cv_file.filename.lower().endswith(".pdf"))
    if ocr and not is_pdf:
        error = "La lecture OCR ne fonctionne que sur un fichier PDF."
    elif cv_file and cv_file.filename:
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
            # OCR à la demande, ou automatiquement quand le PDF ne contient presque pas de texte (scan, image).
            if not error and is_pdf and (ocr or len(cv_text.strip()) < core.MIN_PDF_TEXT_CHARS):
                try:
                    cv_text = await run_in_threadpool(core.ocr_pdf, data)  # plusieurs secondes : hors de la boucle
                    used_ocr = True
                except core.OCRError as e:
                    error = str(e)
                if not error and not cv_text.strip():
                    error = ("Aucun texte trouvé dans ce PDF, même avec la lecture OCR. Utilise le prompt "
                             "« Récupérer le texte avec ton IA » sous le champ du fichier.")
    if not error and not cv_text.strip():
        error = "Ajoute ton CV : un fichier ou le texte collé."
    if not error and not description.strip() and not keywords.strip():
        error = "Renseigne au moins la description de l'offre ou ses mots-clés."
    if error:
        return templates.TemplateResponse(request, "index.html", {"error": error, "form": form,
                                                                  "history": load_history(conn, user_id),
                                                                  "extract_prompt": core.EXTRACT_PROMPT},
                                          status_code=400)
    with conn:
        cur = conn.execute(
            "INSERT INTO analyses (user_id, company, title, description, keywords, link, cv_text, why_company) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, company.strip(), title.strip(), description.strip(), keywords.strip(), link.strip(),
             cv_text.strip(), why_company.strip()))
    return redirect(f"/analyses/{cur.lastrowid}" + ("?ocr=1" if used_ocr else ""))


def prompts(a, profile: dict) -> tuple[list[str], bool, str, str]:
    """Mots-clés retenus, s'ils ont été devinés, prompt CV et prompt lettre."""
    keywords = core.parse_keywords(a["keywords"])
    auto_keywords = not keywords
    if auto_keywords:
        keywords = core.extract_keywords_fallback(a["description"])
    missing = core.score(keywords, a["cv_text"])[2]
    cv_prompt = core.build_prompt(dict(a), a["cv_text"], keywords, missing, profile)
    letter_prompt = core.build_letter_prompt(dict(a), a["rewritten_cv"] or a["cv_text"], profile)
    return keywords, auto_keywords, cv_prompt, letter_prompt


def render_analysis(request: Request, a, profile: dict, read_by_ocr: bool = False):
    keywords, auto_keywords, cv_prompt, letter_prompt = prompts(a, profile)
    return templates.TemplateResponse(request, "analysis.html", {
        "a": a, "keywords": keywords, "auto_keywords": auto_keywords,
        "before": core.score(keywords, a["cv_text"]),
        "after": core.score(keywords, a["rewritten_cv"]) if a["rewritten_cv"] else None,
        "prompt": cv_prompt, "letter_prompt": letter_prompt,
        "has_profile": any(profile.values()), "read_by_ocr": read_by_ocr,
    })


@app.get("/analyses/{analysis_id}")
def show_analysis(request: Request, analysis_id: int, ocr: bool = False, user_id: int = Depends(current_user),
                  conn=Depends(get_conn)):
    return render_analysis(request, get_analysis(conn, analysis_id, user_id), db.get_profile(conn, user_id), ocr)


@app.post("/analyses/{analysis_id}/cv")
def update_cv(analysis_id: int, cv_text: str = Form(...), user_id: int = Depends(current_user),
              conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    with conn:
        conn.execute("UPDATE analyses SET cv_text = ? WHERE id = ? AND user_id = ?",
                     (cv_text.strip(), analysis_id, user_id))
    return redirect(f"/analyses/{analysis_id}")


def save_cv_result(conn, analysis_id: int, user_id: int, ai_response: str) -> None:
    rewritten, notes = core.parse_ai_response(ai_response)
    with conn:
        conn.execute("UPDATE analyses SET rewritten_cv = ?, ai_notes = ? WHERE id = ? AND user_id = ?",
                     (rewritten, notes, analysis_id, user_id))


def save_letter(conn, analysis_id: int, user_id: int, letter: str) -> None:
    with conn:
        conn.execute("UPDATE analyses SET cover_letter = ? WHERE id = ? AND user_id = ?",
                     (core.strip_fences(letter), analysis_id, user_id))


@app.post("/analyses/{analysis_id}/result")
def save_result(analysis_id: int, ai_response: str = Form(...), user_id: int = Depends(current_user),
                conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    save_cv_result(conn, analysis_id, user_id, ai_response)
    return redirect(f"/analyses/{analysis_id}#resultat")


@app.post("/analyses/{analysis_id}/letter")
def save_letter_route(analysis_id: int, ai_response: str = Form(...), user_id: int = Depends(current_user),
                      conn=Depends(get_conn)):
    get_analysis(conn, analysis_id, user_id)
    save_letter(conn, analysis_id, user_id, ai_response)
    return redirect(f"/analyses/{analysis_id}#lettre")


@app.get("/analyses/{analysis_id}/export/{kind}.{fmt}")
def export_file(analysis_id: int, kind: str, fmt: str, user_id: int = Depends(current_user), conn=Depends(get_conn)):
    a = get_analysis(conn, analysis_id, user_id)
    text = {"cv": a["rewritten_cv"], "lettre": a["cover_letter"]}.get(kind)
    if not text or fmt not in ("docx", "pdf"):
        raise HTTPException(status_code=404)
    data = export.to_docx(text) if fmt == "docx" else export.to_pdf(text)
    media = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document" if fmt == "docx"
             else "application/pdf")
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{export.filename(kind, a, fmt)}"'})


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
