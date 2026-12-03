"""Génération automatique via l'API Claude, active seulement si ANTHROPIC_API_KEY est défini."""
import os

import anthropic


class AIError(Exception):
    """Message d'erreur affichable tel quel à l'utilisateur."""


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def generate(prompt: str) -> str:
    try:
        response = anthropic.Anthropic().beta.messages.create(
            model=os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5"),
            max_tokens=16000,
            output_config={"effort": "medium"},
            # Si le modèle refuse par erreur (faux positif de sécurité), l'API relance sur un modèle de secours.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError:
        raise AIError("Clé API Claude invalide : vérifie la variable ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        raise AIError("Trop de demandes envoyées à Claude. Réessaie dans quelques minutes.")
    except anthropic.APIStatusError as e:
        raise AIError(f"L'API Claude a renvoyé une erreur ({e.status_code}). Vérifie le crédit du compte, "
                      "ou utilise le copier-coller.")
    except anthropic.APIConnectionError:
        raise AIError("Impossible de joindre l'API Claude. Réessaie plus tard ou utilise le copier-coller.")
    if response.stop_reason == "refusal":
        raise AIError("Claude a refusé de traiter cette demande. Utilise le copier-coller avec une autre IA.")
    if response.stop_reason == "max_tokens":
        raise AIError("La réponse de Claude a été coupée. Réessaie ou utilise le copier-coller.")
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise AIError("Claude a renvoyé une réponse vide. Réessaie.")
    return text
