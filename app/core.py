"""Logique métier sans dépendance web : lecture du CV, mots-clés, score, prompt."""
import io
import re
import unicodedata
from collections import Counter
from pathlib import Path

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


# Le prompt vit dans un fichier texte pour pouvoir le relire et le retoucher sans toucher au code.
CV_PROMPT_TEMPLATE = (Path(__file__).parent / "prompt_cv_ats.txt").read_text(encoding="utf-8")


def build_prompt(offer: dict, cv_text: str, keywords: list[str], missing: list[str], profile: dict | None = None) -> str:
    extra = []
    if offer.get("link"):
        extra.append(f"Lien de l'annonce : {offer['link']}")
    if missing:
        extra.append("Mots-clés absents du CV actuel (à intégrer seulement si c'est justifié) : " + ", ".join(missing))
    extra += _profile_lines(profile,
        "Utilise ce profil UNIQUEMENT pour le ton du « Profil » en tête de CV et le choix des mots. Ce n'est PAS "
        "une source de faits : n'en tire aucune compétence, expérience ou réalisation. Respecte la rubrique « À éviter ».")
    values = {
        "ENTREPRISE": offer.get("company") or "non précisée",
        "POSTE": offer.get("title") or "non précisé",
        "DESCRIPTION_OFFRE": offer.get("description") or "(non fournie)",
        "MOTS_CLES": ", ".join(keywords) or "(à repérer dans la description)",
        "COMPLEMENTS": "\n".join(extra) + "\n" if extra else "",
        "CV_ORIGINE": cv_text,
    }
    # Une seule passe : un {{…}} écrit dans le CV ou l'offre n'est jamais remplacé.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], CV_PROMPT_TEMPLATE).strip()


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


_BLOCKS = ("cv_texte", "cv_pdf_html", "mots_cles_non_integres")
_DELIMITERS = set(_BLOCKS) | {f"fin_{b}" for b in _BLOCKS}


def _delimiter(line: str) -> str:
    """« **===== CV_TEXTE =====** » → « cv_texte » : les IA décorent souvent les délimiteurs."""
    return re.sub(r"[^a-z_]", "", re.sub(r"[\s-]+", "_", normalize(line))).strip("_")


def _block(lines: list[str], keys: list[str], name: str) -> str:
    if name not in keys:
        return ""
    start = keys.index(name) + 1
    end = next((i for i in range(start, len(keys)) if keys[i] in _DELIMITERS), len(lines))
    return strip_fences("\n".join(lines[start:end]))


def parse_ai_response(text: str) -> tuple[str, str]:
    """Sépare le CV réécrit des notes de l'IA. La version HTML est ignorée : jamais affichée ni comptée."""
    text = strip_fences(text)
    lines = text.splitlines()
    keys = [_delimiter(l) for l in lines]
    if "cv_texte" in keys:
        return _block(lines, keys, "cv_texte"), _block(lines, keys, "mots_cles_non_integres")
    # Ancien format (une réponse à un prompt copié avant la mise à jour) : CV, marqueur, notes.
    for i, line in enumerate(lines):
        bare = re.sub(r"[*#=:_\s-]+", " ", normalize(line)).strip()
        if re.fullmatch(r"mots? ?cles? non integr\w*", bare):
            return "\n".join(lines[:i]).strip(), "\n".join(lines[i + 1:]).strip()
    return text, ""
