"""Public-client ChatGPT plan sign-in. Credentials never enter agent databases."""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import time
import urllib.parse

from .network import json_request, request
from .security import ArasError, atomic_json, checked_path, file_lock, label

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
JWKS = ISSUER + "/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


def validate_identity(token, client_id, nonce, previous_subject=None):
    try:
        import jwt
    except ImportError:
        raise ArasError("Sign-in requires: pip install '.[auth]'") from None
    try:
        key = jwt.PyJWKClient(JWKS, timeout=20).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                            leeway=5, options={"require": ["exp", "iat", "sub", "nonce"]})
        if not secrets.compare_digest(str(claims["nonce"]), nonce):
            raise ValueError("nonce")
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("subject")
        if previous_subject and claims["sub"] != previous_subject:
            raise ValueError("account mismatch")
        audience = claims["aud"]
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != client_id:
            raise ValueError("authorized party")
        return claims
    except Exception:
        raise ArasError("OpenAI identity verification failed. No credentials were activated.") from None


def callback_values(query, state, old_client_id=None):
    values = urllib.parse.parse_qs(query, keep_blank_values=True)
    if any(len(values.get(key, [])) != 1 for key in ("state",)):
        raise ArasError("Invalid sign-in callback.")
    if not secrets.compare_digest(values["state"][0], state):
        raise ArasError("Sign-in state did not match.")
    if "error" in values:
        raise ArasError("Sign-in was declined or could not be completed.")
    if len(values.get("code", [])) != 1 or not values["code"][0]:
        raise ArasError("Sign-in callback is missing a code.")
    if len(values.get("client_id", [])) > 1:
        raise ArasError("Invalid sign-in client ID.")
    client_id = values.get("client_id", [old_client_id])[0]
    if not client_id or client_id == "dynamic_agent_client":
        raise ArasError("Sign-in did not return an issued client ID.")
    if old_client_id and client_id != old_client_id:
        raise ArasError("Sign-in changed the selected account registration.")
    return values["code"][0], client_id


def credential_path(platform, connection):
    return checked_path(platform.secrets, "openai-" + label(connection) + ".json")


def read_record(platform, connection):
    path = credential_path(platform, connection)
    return json.loads(path.read_text()) if path.exists() else {}


def save_tokens(platform, connection, tokens, registration):
    scopes = tokens.get("scope", "").split()
    required = {"chatgpt.tokens.use.direct", "resource.invoke"}
    if not required.issubset(scopes):
        raise ArasError("ChatGPT plan usage permission was not granted. No credentials were activated.")
    if (not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]
            or tokens.get("token_type", "").lower() != "bearer"
            or not isinstance(tokens.get("expires_in"), (int, float))
            or tokens["expires_in"] <= 0):
        raise ArasError("OpenAI returned an incomplete credential record.")
    record = dict(registration)
    record.update({"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
                   "id_token": tokens.get("id_token", registration.get("id_token")), "scopes": scopes,
                   "expires_at": time.time() + tokens["expires_in"]})
    atomic_json(credential_path(platform, connection), record)
    return record


def login(platform, connection="default", show=print, timeout=180):
    # Import before starting the authorization ceremony so missing dependencies fail early.
    try:
        import jwt  # noqa: F401
    except ImportError:
        raise ArasError("Sign-in requires: pip install '.[auth]'") from None
    with file_lock(checked_path(platform.locks, "oauth-" + label(connection) + ".lock"), blocking=False):
        old = read_record(platform, connection)
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        result = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # Request URLs contain authorization codes.

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path != "/auth/callback":
                    self.send_error(404)
                    return
                try:
                    result["values"] = callback_values(parsed.query, state, old.get("client_id"))
                    body = b"Sign-in callback received. Return to the Aras terminal."
                    status = 200
                except ArasError as error:
                    result["error"] = error
                    body, status = b"Sign-in could not be verified. Return to Aras.", 400
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        try:
            server = HTTPServer(("127.0.0.1", 0), Handler)
        except OSError:
            raise ArasError("Could not start the local sign-in callback listener.") from None
        redirect_uri = f"http://127.0.0.1:{server.server_port}/auth/callback"
        parameters = {"client_id": old.get("client_id", "dynamic_agent_client"),
                      "ext_agent_host_id": platform.config()["host_id"], "response_type": "code",
                      "redirect_uri": redirect_uri, "scope": SCOPES, "resource": RESOURCE,
                      "state": state, "nonce": nonce, "code_challenge_method": "S256",
                      "code_challenge": challenge}
        if not old.get("client_id"):
            parameters["agent_name_hint"] = "Aras"
        # Deliberately omit ID-token hints from the displayed URL.
        show("Continue with ChatGPT: open this link in your browser on this machine.")
        show(AUTHORIZE + "?" + urllib.parse.urlencode(parameters))
        server.timeout = 1
        deadline = time.monotonic() + timeout
        try:
            while not result and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()
        if "error" in result:
            raise result["error"]
        if "values" not in result:
            raise ArasError("Sign-in timed out. Start a new attempt.")
        code, client_id = result["values"]
        tokens = json_request(TOKEN, {"grant_type": "authorization_code", "client_id": client_id,
                             "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri,
                             "resource": RESOURCE}, form=True)
        claims = validate_identity(tokens.get("id_token", ""), client_id, nonce, old.get("subject"))
        registration = {"client_id": client_id, "subject": claims["sub"], "issuer": ISSUER,
                        "email": claims.get("email"), "ext_agent_host_id": platform.config()["host_id"]}
        save_tokens(platform, connection, tokens, registration)
        show("ChatGPT account connected. Use 'ai models' to choose and verify a model.")


def access_token(platform, connection):
    with file_lock(checked_path(platform.locks, "oauth-" + label(connection) + ".lock")):
        record = read_record(platform, connection)
        if not record.get("access_token"):
            raise ArasError(f"Connection '{connection}' is not signed in. Run: python -m aras ai login {connection}")
        if record["expires_at"] > time.time() + 60:
            return record["access_token"]
        if not record.get("refresh_token"):
            raise ArasError("ChatGPT session expired. Sign in again.")
        tokens = json_request(TOKEN, {"grant_type": "refresh_token", "client_id": record["client_id"],
                             "refresh_token": record["refresh_token"], "resource": RESOURCE}, form=True)
        if not tokens.get("refresh_token"):
            raise ArasError("Refresh returned no rotating refresh token. Sign in again.")
        # OAuth refresh may omit scope when unchanged.
        tokens.setdefault("scope", " ".join(record["scopes"]))
        record = save_tokens(platform, connection, tokens, record)
        return record["access_token"]


def logout(platform, connection, show=print):
    with file_lock(checked_path(platform.locks, "oauth-" + label(connection) + ".lock")):
        record = read_record(platform, connection)
        confirmed = not record.get("refresh_token")
        if record.get("refresh_token"):
            try:
                discovery = json_request(ISSUER + "/.well-known/openid-configuration")
                endpoint = discovery["revocation_endpoint"]
                if not endpoint.startswith(ISSUER + "/"):
                    raise ArasError("Unexpected revocation endpoint.")
                with request(endpoint, {"token": record["refresh_token"], "token_type_hint": "refresh_token",
                             "client_id": record["client_id"]}, form=True):
                    confirmed = True
            except (ArasError, KeyError):
                confirmed = False
        for key in ("access_token", "refresh_token", "id_token", "expires_at", "scopes"):
            record.pop(key, None)
        atomic_json(credential_path(platform, connection), record)
        show("Signed out locally." if confirmed else
             "Signed out locally; remote revocation was not confirmed. Disconnect Aras in ChatGPT Settings.")
