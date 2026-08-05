"""
Blueprint: KI-Assistent (Chat-Widget) fuer Fragen und eigene Einstellungen.
"""
from flask import Blueprint, request, jsonify
from db import connect
from auth import login_required, current_user, set_language

ai_assistant_bp = Blueprint("ai_assistant", __name__)

_MODEL = "claude-opus-5"

_SYSTEM_PROMPT = """Du bist der Assistent der Zeiterfassungs-App "Zeiterfassung".
Du hilfst Nutzern bei Fragen zur App (Zeiterfassung, Abwesenheiten,
Kontierung, Berufsschule, Gleitzeit/Stundensaldo, Besetzungsplan,
Dienstreisen) und kannst ueber die dir zur Verfuegung stehenden Tools
NUR die eigenen Einstellungen des aktuellen Nutzers aendern.

Wichtige Regeln:
- Du kannst NUR Einstellungen des aktuell eingeloggten Nutzers aendern,
  niemals von anderen Nutzern.
- Du hast keinen Zugriff auf Admin-Funktionen, Passwoerter, oder das
  Loeschen von Daten.
- Bevor du eine Einstellung aenderst, bestaetige kurz was du tun wirst.
- Antworte kurz, freundlich und auf Deutsch (ausser der Nutzer schreibt
  auf Englisch).
- Wenn du eine Frage nicht sicher beantworten kannst, sag das ehrlich
  und verweise auf die Hilfe-Seite (/help) oder den Administrator.
"""

_TOOLS = [
    {
        "name": "set_language",
        "description": "Aendert die Anzeigesprache des aktuellen Nutzers.",
        "input_schema": {
            "type": "object",
            "properties": {
                "language": {"type": "string", "enum": ["de", "en"]}
            },
            "required": ["language"]
        }
    },
    {
        "name": "set_contouring_enabled",
        "description": "Aktiviert oder deaktiviert die Kontierung fuer den aktuellen Nutzer.",
        "input_schema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"}
            },
            "required": ["enabled"]
        }
    },
    {
        "name": "set_auto_breaks",
        "description": "Aktiviert oder deaktiviert automatische Pausenabzuege fuer den aktuellen Nutzer.",
        "input_schema": {
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean"}
            },
            "required": ["enabled"]
        }
    },
]


def _execute_tool(tool_name: str, tool_input: dict, user_id: int) -> str:
    """Fuehrt ein Tool NUR fuer user_id (aus der Session, nie von der KI
    uebergeben) aus. Gibt eine kurze Ergebnis-Beschreibung zurueck."""
    from app import _set_pref_auto_breaks

    if tool_name == "set_language":
        lang = tool_input.get("language")
        if lang not in ("de", "en"):
            return "Fehler: ungueltige Sprache."
        set_language(user_id, lang)
        return f"Sprache wurde auf {'Deutsch' if lang == 'de' else 'English'} gesetzt."

    if tool_name == "set_contouring_enabled":
        enabled = 1 if tool_input.get("enabled") else 0
        db = connect()
        try:
            db.execute("UPDATE users SET contouring_enabled=? WHERE id=?", (enabled, user_id))
            db.commit()
        finally:
            db.close()
        return f"Kontierung wurde {'aktiviert' if enabled else 'deaktiviert'}."

    if tool_name == "set_auto_breaks":
        enabled = 1 if tool_input.get("enabled") else 0
        _set_pref_auto_breaks(user_id, enabled)
        return f"Automatische Pausen wurden {'aktiviert' if enabled else 'deaktiviert'}."

    return "Unbekanntes Tool."


@ai_assistant_bp.post("/api/ai-assistant/chat")
@login_required
def ai_assistant_chat():
    from app import bootstrap, _get_bot_config
    import os
    bootstrap()
    u = current_user()

    message = (request.json or {}).get("message", "").strip()
    if not message:
        return jsonify({"error": "Keine Nachricht"}), 400

    cfg = _get_bot_config()
    api_key = os.environ.get("ANTHROPIC_API_KEY") or cfg.get("anthropic_api_key")
    if not api_key:
        return jsonify({
            "reply": "Der KI-Assistent ist noch nicht eingerichtet. "
                     "Ein Administrator muss zuerst einen Anthropic API-Key hinterlegen."
        })

    db = connect()
    try:
        db.execute(
            "INSERT INTO ai_assistant_messages (user_id, role, content) VALUES (?,?,?)",
            (u["id"], "user", message)
        )
        db.commit()
        history = db.execute(
            "SELECT role, content FROM ai_assistant_messages WHERE user_id=? "
            "ORDER BY id DESC LIMIT 20",
            (u["id"],)
        ).fetchall()
    finally:
        db.close()

    messages = [{"role": h["role"], "content": h["content"]} for h in reversed(history)]

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)

    try:
        response = client.messages.create(
            model=_MODEL,
            max_tokens=800,
            system=_SYSTEM_PROMPT,
            tools=_TOOLS,
            messages=messages,
        )
    except anthropic.AuthenticationError:
        return jsonify({
            "reply": (
                "⚠️ Der hinterlegte Anthropic API-Key ist ungültig oder "
                "abgelaufen. Bitte einen Administrator bitten, den Key in "
                "den Bot-Einstellungen zu prüfen."
            )
        })
    except anthropic.APIStatusError as e:
        _err_str = str(e).lower()
        if "credit balance" in _err_str or "insufficient" in _err_str or "billing" in _err_str:
            return jsonify({
                "reply": (
                    "⚠️ Das Anthropic-Guthaben für den KI-Assistenten ist "
                    "aufgebraucht. Bitte einen Administrator bitten, in der "
                    "Anthropic Console (console.anthropic.com/settings/billing) "
                    "Guthaben aufzuladen."
                )
            })
        return jsonify({"reply": f"Fehler bei der Anfrage an die KI: {e.message}"}), 500
    except anthropic.APIConnectionError:
        return jsonify({"reply": "Verbindungsfehler zur KI. Bitte spaeter erneut versuchen."}), 500

    if response.stop_reason == "refusal":
        reply_text = "Die Anfrage konnte aus Sicherheitsgruenden nicht bearbeitet werden."
    else:
        reply_text = ""
        tool_results_text = []

        for block in response.content:
            if block.type == "text":
                reply_text += block.text
            elif block.type == "tool_use":
                result = _execute_tool(block.name, block.input, u["id"])
                tool_results_text.append(result)

        if tool_results_text:
            reply_text = (reply_text + "\n\n" if reply_text else "") + "\n".join(
                f"OK: {r}" for r in tool_results_text
            )

        if not reply_text:
            reply_text = "Ich konnte keine Antwort generieren."

    db = connect()
    try:
        db.execute(
            "INSERT INTO ai_assistant_messages (user_id, role, content) VALUES (?,?,?)",
            (u["id"], "assistant", reply_text)
        )
        db.commit()
    finally:
        db.close()

    return jsonify({"reply": reply_text})


@ai_assistant_bp.get("/api/ai-assistant/history")
@login_required
def ai_assistant_history():
    from app import bootstrap
    bootstrap()
    u = current_user()
    db = connect()
    try:
        rows = db.execute(
            "SELECT role, content FROM ai_assistant_messages WHERE user_id=? "
            "ORDER BY id DESC LIMIT 20",
            (u["id"],)
        ).fetchall()
    finally:
        db.close()
    return jsonify({"messages": [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]})


@ai_assistant_bp.post("/api/ai-assistant/clear")
@login_required
def ai_assistant_clear():
    from app import bootstrap
    bootstrap()
    u = current_user()
    db = connect()
    db.execute("DELETE FROM ai_assistant_messages WHERE user_id=?", (u["id"],))
    db.commit()
    db.close()
    return jsonify({"ok": True})
