"""
Blueprint: Passkey-Registrierung und -Login (WebAuthn/FIDO2).
"""
from flask import Blueprint, request, jsonify, session, redirect, url_for, Response
from db import connect
from auth import login_required, current_user
import base64

passkeys_bp = Blueprint("passkeys", __name__)


def _rp_id():
    """Relying Party ID — die Domain ohne Schema/Port, aus request.host abgeleitet."""
    return request.host.split(":")[0]


def _rp_origin():
    return request.url_root.rstrip("/")


@passkeys_bp.get("/settings/passkeys/register/options")
@login_required
def passkey_register_options():
    from app import bootstrap
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor
    bootstrap()
    u = current_user()

    db = connect()
    existing = db.execute(
        "SELECT credential_id FROM webauthn_credentials WHERE user_id=?", (u["id"],)
    ).fetchall()
    db.close()

    exclude = [
        PublicKeyCredentialDescriptor(id=base64.urlsafe_b64decode(e["credential_id"] + "=="))
        for e in existing
    ]

    options = generate_registration_options(
        rp_id=_rp_id(),
        rp_name="Zeiterfassung",
        user_id=str(u["id"]).encode(),
        user_name=u["username"],
        user_display_name=u.get("display_name") or u["username"],
        exclude_credentials=exclude,
    )
    session["passkey_reg_challenge"] = base64.urlsafe_b64encode(options.challenge).decode()
    return Response(options_to_json(options), mimetype="application/json")


@passkeys_bp.post("/settings/passkeys/register/verify")
@login_required
def passkey_register_verify():
    from app import bootstrap
    from webauthn import verify_registration_response
    from webauthn.helpers import parse_registration_credential_json
    bootstrap()
    u = current_user()

    challenge_b64 = session.pop("passkey_reg_challenge", None)
    if not challenge_b64:
        return jsonify({"ok": False, "error": "Kein aktiver Registrierungsvorgang."}), 400
    challenge = base64.urlsafe_b64decode(challenge_b64 + "==")

    body = request.get_json(silent=True) or {}
    device_name = body.pop("device_name", "") if isinstance(body, dict) else ""

    try:
        credential = parse_registration_credential_json(body)
        result = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=_rp_id(),
            expected_origin=_rp_origin(),
        )
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

    cred_id_b64 = base64.urlsafe_b64encode(result.credential_id).decode()
    pubkey_b64 = base64.urlsafe_b64encode(result.credential_public_key).decode()

    db = connect()
    db.execute(
        "INSERT INTO webauthn_credentials (user_id, credential_id, public_key, sign_count, device_name) "
        "VALUES (?,?,?,?,?)",
        (u["id"], cred_id_b64, pubkey_b64, result.sign_count, device_name or "Unbenanntes Gerät")
    )
    db.commit()
    db.close()
    return jsonify({"ok": True})


@passkeys_bp.get("/login/passkey/options")
def passkey_login_options():
    from app import bootstrap
    from webauthn import generate_authentication_options, options_to_json
    bootstrap()
    options = generate_authentication_options(rp_id=_rp_id())
    session["passkey_auth_challenge"] = base64.urlsafe_b64encode(options.challenge).decode()
    return Response(options_to_json(options), mimetype="application/json")


@passkeys_bp.post("/login/passkey/verify")
def passkey_login_verify():
    from app import bootstrap
    from webauthn import verify_authentication_response
    from webauthn.helpers import parse_authentication_credential_json
    bootstrap()

    challenge_b64 = session.pop("passkey_auth_challenge", None)
    if not challenge_b64:
        return jsonify({"ok": False, "error": "Kein aktiver Login-Vorgang."}), 400
    challenge = base64.urlsafe_b64decode(challenge_b64 + "==")

    body = request.get_json(silent=True) or {}
    try:
        credential = parse_authentication_credential_json(body)
    except Exception:
        return jsonify({"ok": False, "error": "Ungültige Anfrage."}), 400

    cred_id_b64 = base64.urlsafe_b64encode(credential.raw_id).decode()
    db = connect()
    stored = db.execute(
        "SELECT * FROM webauthn_credentials WHERE credential_id=?", (cred_id_b64,)
    ).fetchone()
    if not stored:
        db.close()
        return jsonify({"ok": False, "error": "Unbekannter Passkey."}), 400

    try:
        result = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=_rp_id(),
            expected_origin=_rp_origin(),
            credential_public_key=base64.urlsafe_b64decode(stored["public_key"] + "=="),
            credential_current_sign_count=stored["sign_count"],
        )
    except Exception as e:
        db.close()
        return jsonify({"ok": False, "error": str(e)}), 400

    db.execute(
        "UPDATE webauthn_credentials SET sign_count=?, last_used_at=datetime('now') WHERE id=?",
        (result.new_sign_count, stored["id"])
    )
    db.commit()

    user_row = db.execute("SELECT id, is_active FROM users WHERE id=?", (stored["user_id"],)).fetchone()
    db.close()
    if not user_row or not user_row["is_active"]:
        return jsonify({"ok": False, "error": "Benutzer nicht gefunden."}), 400

    session.clear()
    session.permanent = True
    session["user_id"] = user_row["id"]
    return jsonify({"ok": True, "redirect": "/"})


@passkeys_bp.post("/settings/passkeys/<int:cred_id>/delete")
@login_required
def passkey_delete(cred_id: int):
    from app import bootstrap
    bootstrap()
    u = current_user()
    db = connect()
    db.execute("DELETE FROM webauthn_credentials WHERE id=? AND user_id=?", (cred_id, u["id"]))
    db.commit()
    db.close()
    return redirect(url_for("settings.settings_view") + "#acc-security")
