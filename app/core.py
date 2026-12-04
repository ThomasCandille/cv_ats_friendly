"""Logique métier sans dépendance web : lecture du CV, mots-clés, score, prompt."""
import io
import re
import unicodedata
from collections import Counter

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def extract_cv_text(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages).strip()
    if name.endswith(".docx"):
        from docx import Document
        from docx.oxml.ns import qn
        # Tous les paragraphes, y compris dans les tableaux et zones de texte (CV en colonnes).
        body = Document(io.BytesIO(data)).element.body
        lines = ["".join(t.text or "" for t in p.iter(qn("w:t"))) for p in body.iter(qn("w:p"))]
        # shortcut: une zone de texte existe en double (version de secours) ; on ne retire que les doublons consécutifs.
        return "\n".join(l for i, l in enumerate(lines) if i == 0 or l != lines[i - 1]).strip()
    if name.endswith((".txt", ".md")):
        return data.decode("utf-8", errors="replace").strip()
    raise ValueError("Format non supporté : utilise un PDF, un .docx ou un .txt.")


MIN_PDF_TEXT_CHARS = 100  # en dessous, le PDF est sans doute une image : on tente l'OCR
OCR_MAX_PAGES = 3  # shortcut: un CV fait 1 à 2 pages ; au-delà on ignore, pour ménager le processeur
OCR_MAX_PIXELS = 3500  # plus grand côté de l'image rendue : évite qu'une page géante sature la mémoire


class OCRError(Exception):
    """Message affichable tel quel."""


def ocr_pdf(data: bytes) -> str:
    """Lit un PDF scanné par reconnaissance de texte (Tesseract), sur le serveur : rien ne sort de la machine."""
    import pypdfium2 as pdfium
    import pytesseract
    try:
        pdf = pdfium.PdfDocument(data)
    except Exception:
        raise OCRError("Impossible d'ouvrir ce PDF.")
    try:
        pages = []
        for i in range(min(len(pdf), OCR_MAX_PAGES)):
            page = pdf[i]
            scale = min(300 / 72, OCR_MAX_PIXELS / max(page.get_size()))
            image = page.render(scale=scale).to_pil()
            pages.append(pytesseract.image_to_string(image, lang="fra+eng", timeout=60))
        return "\n".join(pages).strip()
    except pytesseract.TesseractNotFoundError:
        raise OCRError("La lecture OCR n'est pas installée sur ce serveur. Colle le texte du CV à la place.")
    except RuntimeError:
        raise OCRError("La lecture OCR a pris trop de temps. Colle le texte du CV à la place.")
    finally:
        pdf.close()


EXTRACT_PROMPT = """Voici mon CV en pièce jointe. Recopie intégralement son texte, tel quel.

Règles :
- Ne reformule rien, ne corrige rien, ne résume rien, n'ajoute rien.
- Respecte l'ordre de lecture : si le CV est en colonnes, recopie d'abord une colonne entière, puis l'autre.
- Garde les titres de sections, les dates, les noms d'entreprises et les intitulés de postes exactement comme ils sont écrits.
- Écris chaque puce sur sa propre ligne, en commençant par « - ».
- Réponds uniquement avec le texte brut du CV, sans introduction, sans commentaire et sans mise en forme markdown."""


def normalize(text: str) -> str:
    """Minuscules, sans accents : « Gestion de Projet » == « gestion de projet »."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def parse_keywords(raw: str) -> list[str]:
    """Liste saisie à la main, séparée par virgules, points-virgules ou retours à la ligne."""
    seen, result = set(), []
    for kw in re.split(r"[,;\n]", raw):
        kw = " ".join(kw.split())
        if kw and normalize(kw) not in seen:
            seen.add(normalize(kw))
            result.append(kw)
    return result


_STOPWORDS = set(normalize("""
a afin ai au aux avec avez avons ce ces cette chez dans de des du elle en et etc etre eux il ils
je la le les leur leurs lui ma mais me mes mon ne nos notre nous on ou par pas pour qu que qui sa
se ses son sur ta te tes ton tu un une vos votre vous y plus tres tout tous toute toutes sein
ainsi aussi bien comme dont faire fait si sont sera seront avoir peut doit afin entre lors
poste profil mission missions entreprise equipe equipes recherchons rejoindre candidat candidate
experience experiences ans annee annees h/f f/h cdi cdd type niveau minimum idealement
""").split())


def extract_keywords_fallback(description: str, limit: int = 15) -> list[str]:
    # shortcut: simple fréquence de mots/bigrammes, bruitée ; remplacer par une extraction IA quand la clé API arrivera.
    words = re.findall(r"[a-z0-9+#.\-]{2,}", normalize(description))
    words = [w.strip(".-") for w in words]
    counts = Counter(w for w in words if w and w not in _STOPWORDS and not w.isdigit())
    for a, b in zip(words, words[1:]):
        if a not in _STOPWORDS and b not in _STOPWORDS and a and b:
            counts[f"{a} {b}"] += 2  # un bigramme répété est plus parlant qu'un mot seul
    return [kw for kw, n in counts.most_common(limit) if n >= 2]


def keyword_in(keyword: str, text_norm: str) -> bool:
    parts = [re.escape(p) for p in normalize(keyword).split()]
    # « C » ne doit pas matcher « C++ » ni « C# »
    return re.search(r"(?<![\w+#])" + r"\s+".join(parts) + r"(?![\w+#])", text_norm) is not None


def score(keywords: list[str], text: str) -> tuple[int, list[str], list[str]]:
    """Retourne (pourcentage, trouvés, manquants)."""
    if not keywords:
        return 0, [], []
    text_norm = normalize(text)
    found = [k for k in keywords if keyword_in(k, text_norm)]
    missing = [k for k in keywords if k not in found]
    return round(100 * len(found) / len(keywords)), found, missing


NOTES_MARKER = "=== MOTS-CLÉS NON INTÉGRÉS ==="


PROFILE_LABELS = {
    "motivations": "Ce qui me motive, ce que je recherche",
    "strengths": "Mes points forts, avec mes mots",
    "tone": "Mon ton, mes expressions",
    "sample": "Exemple de texte que j'ai écrit (pour le style uniquement)",
    "avoid": "À éviter",
}


def _profile_lines(profile: dict | None, rule: str) -> list[str]:
    filled = [(label, profile[key].strip()) for key, label in PROFILE_LABELS.items() if profile and profile.get(key, "").strip()]
    if not filled:
        return []
    lines = ["", "=== PROFIL PERSONNEL (écrit par le candidat) ===", rule]
    for label, value in filled:
        lines += [f"{label} :", value]
    return lines


def build_prompt(offer: dict, cv_text: str, keywords: list[str], missing: list[str], profile: dict | None = None) -> str:
    lines = [
        "Tu es un expert en recrutement et en systèmes de suivi des candidatures (ATS).",
        "Ta mission : réécrire le CV ci-dessous pour qu'il passe les filtres ATS de l'offre d'emploi, "
        "en restant strictement fidèle au parcours réel du candidat.",
        "",
        "RÈGLES ABSOLUES",
        "1. N'invente RIEN : aucune compétence, expérience, diplôme, certification, chiffre ou date "
        "qui ne figure pas dans le CV d'origine.",
        "2. Conserve TOUTES les expériences professionnelles, dans l'ordre chronologique inverse. "
        "Elles restent la partie la plus importante du CV.",
        "3. Reformule avec le vocabulaire exact de l'offre quand le CV décrit déjà la même chose "
        "avec d'autres mots (ex. « suivi de chantier » → « pilotage de projet » si c'est bien le cas).",
        "4. Intègre un mot-clé manquant uniquement si l'expérience réelle le justifie. Sinon, laisse-le de côté.",
        "5. Écris en français.",
        "",
        "FORMAT COMPATIBLE ATS",
        "- Texte brut uniquement : pas de tableau, pas de colonnes, pas d'emoji, pas de markdown (#, **).",
        "- Titres de sections standards : « Profil », « Expérience professionnelle », « Formation », "
        "« Compétences », « Langues », « Centres d'intérêt » (seulement ceux qui s'appliquent).",
        "- Pour chaque expérience : intitulé du poste, entreprise, lieu, dates (MM/AAAA – MM/AAAA), "
        "puis des puces « - » commençant par un verbe d'action.",
        "- Un court « Profil » de 2-3 lignes en tête, orienté vers le poste visé.",
        "- Reprends tels quels l'intitulé du poste et les compétences clés de l'offre quand c'est honnête.",
        "",
        "FORMAT DE TA RÉPONSE",
        "Réponds uniquement avec le CV réécrit, sans introduction ni commentaire. "
        f"Ensuite, sur une ligne seule, écris exactement : {NOTES_MARKER}",
        "puis liste les mots-clés de l'offre que tu n'as pas pu intégrer honnêtement, "
        "avec une demi-ligne d'explication pour chacun.",
        "",
        "=== OFFRE D'EMPLOI ===",
        f"Entreprise : {offer.get('company') or 'non précisée'}",
        f"Poste : {offer.get('title') or 'non précisé'}",
    ]
    if offer.get("link"):
        lines.append(f"Lien : {offer['link']}")
    lines += ["Description :", offer.get("description") or "(non fournie)", ""]
    if keywords:
        lines.append("Mots-clés importants de l'offre : " + ", ".join(keywords))
    if missing:
        lines.append("Mots-clés absents du CV actuel (à intégrer seulement si c'est justifié) : " + ", ".join(missing))
    lines += _profile_lines(profile,
        "Utilise ce profil UNIQUEMENT pour le ton du « Profil » en tête de CV et le choix des mots. Ce n'est PAS "
        "une source de faits : n'en tire aucune compétence, expérience ou réalisation. Respecte la rubrique « À éviter ».")
    lines += ["", "=== CV D'ORIGINE ===", cv_text]
    return "\n".join(lines)


def strip_fences(text: str) -> str:
    return re.sub(r"^\s*```[a-z]*\s*\n|\n\s*```\s*$", "", text.strip()).strip()


def build_letter_prompt(offer: dict, cv_text: str, profile: dict | None = None) -> str:
    lines = [
        "Tu es un expert en recrutement. Rédige une lettre de motivation en français pour l'offre ci-dessous, "
        "à partir du CV du candidat.",
        "",
        "RÈGLES ABSOLUES",
        "1. N'invente RIEN : chaque compétence, expérience, réalisation ou chiffre cité doit figurer dans le CV.",
        "2. Relie concrètement 2 ou 3 expériences réelles du CV aux besoins exprimés dans l'offre.",
        "3. Reprends le vocabulaire et les mots-clés de l'offre quand c'est honnête.",
        "4. Ton : celui du profil personnel s'il est fourni, sinon professionnel, direct et chaleureux. "
        "Jamais de formules creuses ni de flatterie excessive.",
        "",
        "FORMAT",
        "- Texte brut, sans markdown ni crochets à remplir.",
        "- 250 à 350 mots, une page maximum.",
        "- Structure : objet (« Objet : candidature au poste de … »), formule d'appel, accroche sur l'entreprise "
        "et le poste, deux paragraphes sur l'apport du candidat, conclusion avec proposition d'entretien, "
        "formule de politesse, puis le nom du candidat tel qu'il apparaît dans le CV.",
        "- N'ajoute ni adresse ni date si elles ne sont pas dans le CV.",
        "",
        "Réponds uniquement avec la lettre, sans introduction ni commentaire.",
        "",
        "=== OFFRE D'EMPLOI ===",
        f"Entreprise : {offer.get('company') or 'non précisée'}",
        f"Poste : {offer.get('title') or 'non précisé'}",
        "Description :", offer.get("description") or "(non fournie)",
    ]
    if offer.get("keywords"):
        lines.append("Mots-clés : " + offer["keywords"])
    if offer.get("why_company"):
        lines += ["Pourquoi le candidat veut rejoindre cette entreprise (écrit par lui, à utiliser dans l'accroche) :",
                  offer["why_company"]]
    lines += _profile_lines(profile,
        "Sers-toi de ce profil pour que la lettre sonne comme le candidat : tu peux citer ses motivations. "
        "Les compétences et réalisations viennent uniquement du CV. Imite le style de l'exemple de texte "
        "(longueur des phrases, vocabulaire, niveau de langue) sans en recopier les phrases ni les faits. "
        "Respecte la rubrique « À éviter ».")
    lines += ["", "=== CV DU CANDIDAT ===", cv_text]
    return "\n".join(lines)


def parse_ai_response(text: str) -> tuple[str, str]:
    """Sépare le CV réécrit des notes de l'IA. Tolère l'absence du marqueur et les blocs ``` autour."""
    text = strip_fences(text)
    lines = text.splitlines()
    for i, line in enumerate(lines):
        # Les IA décorent souvent le marqueur (**…**, ## …, « : ») : on compare la ligne nettoyée.
        bare = re.sub(r"[*#=:_\s-]+", " ", normalize(line)).strip()
        if re.fullmatch(r"mots? ?cles? non integr\w*", bare):
            return "\n".join(lines[:i]).strip(), "\n".join(lines[i + 1:]).strip()
    return text, ""
