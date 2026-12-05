"""Sign in with ChatGPT and renew scoped credentials for Responses API requests."""

from base64 import urlsafe_b64encode
import hashlib
import json
import re
import secrets
from threading import Event, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode
from urllib.request import Request, build_opener
import uuid
import webbrowser

from filelock import FileLock, Timeout
from fastapi import FastAPI, Request as APIRequest
from fastapi.responses import PlainTextResponse
import jwt
import uvicorn

from .provider import NoRedirect
from .settings import ArvexError, read_json, write_json


_ISSUER = "https://auth.openai.com"
_RESOURCE = "https://api.openai.com/v1"
_REGISTRATION_CLIENT = "dynamic_agent_client"
_CALLBACK = "/auth/callback"
_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
_PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
_EXPIRED_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                    "refresh_token_invalidated", "refresh_token_reused"}


class OAuthError(ArvexError):
    def __init__(self, status, code=None):
        super().__init__(f"OpenAI rejected the ChatGPT request (HTTP {status}).")
        self.code = code


def _json_request(url, *, form=None, token=None):
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        request = Request(url, data=urlencode(form).encode() if form is not None else None, headers=headers)
        with build_opener(NoRedirect).open(request, timeout=25) as response:
            body = response.read(1_000_001)
        if len(body) <= 1_000_000 and isinstance(data := json.loads(body), dict):
            return data
    except HTTPError as error:
        with error:
            try:
                value = json.loads(error.read(16_384))["error"]
                code = value.get("code") if isinstance(value, dict) else value
            except (KeyError, TypeError, ValueError, OSError):
                code = None
        raise OAuthError(error.code, code if isinstance(code, str) else None) from None
    except (URLError, OSError):
        raise ArvexError("Could not reach OpenAI for ChatGPT sign-in or token renewal.") from None
    except (ValueError, TypeError):
        pass
    raise ArvexError("OpenAI returned an invalid ChatGPT response.")


def _exchange(**form):
    return _json_request(_ISSUER + "/api/accounts/oauth/token", form={**form, "resource": _RESOURCE})


def _callback(query, state, client_id):
    def field(name):
        values = query.get(name, [])
        return values[0] if len(values) == 1 else ""

    if not secrets.compare_digest(field("state").encode(), state.encode()):
        raise ArvexError("The ChatGPT sign-in state did not match.")
    if "error" in query:
        raise ArvexError("ChatGPT sign-in or consent was declined. Run setup again to reconnect.")
    issued = field("client_id") if "client_id" in query else client_id
    if not issued or issued == _REGISTRATION_CLIENT or (client_id and issued != client_id):
        raise ArvexError("The ChatGPT callback did not return the expected client ID.")
    if not (code := field("code")):
        raise ArvexError("The ChatGPT callback did not contain an authorization code.")
    return code, issued


def _authorize(host, previous, show, timeout=180):
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    client_id = previous.get("client_id")
    result = []
    completed = Event()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get(_CALLBACK, response_class=PlainTextResponse)
    async def callback(request: APIRequest):
        try:
            query = parse_qs(request.url.query, keep_blank_values=True, max_num_fields=20)
        except ValueError:
            return PlainTextResponse("Invalid sign-in callback", status_code=400)
        if query.get("state") != [state]:
            return PlainTextResponse("Invalid sign-in state", status_code=400)
        if not result:
            try:
                result.append(_callback(query, state, client_id))
            except ArvexError as error:
                result.append(error)
            completed.set()
        return PlainTextResponse("Return to Arvex to see your sign-in result.",
                                 headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False,
                            timeout_keep_alive=5, timeout_graceful_shutdown=5)
    server = uvicorn.Server(config)
    with config.bind_socket() as listener:
        redirect_uri = f"http://127.0.0.1:{listener.getsockname()[1]}{_CALLBACK}"
        params = {
            "client_id": client_id or _REGISTRATION_CLIENT,
            "ext_agent_host_id": host, "response_type": "code", "redirect_uri": redirect_uri,
            "scope": _SCOPES, "resource": _RESOURCE, "state": state, "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
        }
        if not client_id:
            params["agent_name_hint"] = "Arvex"
        elif not _PLAN_SCOPES.issubset(previous.get("scopes", [])):
            params["prompt"] = "consent"
        authorize = _ISSUER + "/api/accounts/authorize?"
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + timeout
            while not server.started and worker.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                raise ArvexError("Could not start the ChatGPT sign-in callback server.")
            show("Continue with ChatGPT in your browser. If it does not open, visit:\n" + authorize + urlencode(params))
            if previous.get("id_token"):
                params["id_token_hint"] = previous["id_token"]
            webbrowser.open(authorize + urlencode(params))
            completed.wait(max(0, deadline - time.monotonic()))
        finally:
            server.should_exit = True
            worker.join(timeout=10)
    if not result:
        raise ArvexError("ChatGPT sign-in timed out. Run setup again to reconnect.")
    if isinstance(result[0], ArvexError):
        raise result[0]
    code, issued = result[0]
    return issued, nonce, _exchange(grant_type="authorization_code", client_id=issued, code=code,
                                     code_verifier=verifier, redirect_uri=redirect_uri)


def _identity(token, client_id, nonce, previous_subject=None):
    try:
        key = jwt.PyJWKClient(_ISSUER + "/.well-known/jwks.json", timeout=15).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=_ISSUER, audience=client_id,
                            leeway=5, options={"require": ["exp", "iat", "sub", "nonce"]})
        audience = claims["aud"]
        valid_audience = not isinstance(audience, list) or len(audience) == 1 or claims.get("azp") == client_id
        if (claims["nonce"] == nonce and isinstance(claims["sub"], str) and claims["sub"] and valid_audience
                and (previous_subject is None or claims["sub"] == previous_subject)):
            return claims
    except (jwt.PyJWTError, ValueError, TypeError):
        pass
    raise ArvexError("Could not verify the ChatGPT account identity.")


def _token_fields(tokens, previous=None):
    scope = tokens.get("scope")
    scopes = (previous or {}).get("scopes", [])
    if scope is not None:
        scopes = scope.split() if isinstance(scope, str) else []
    record = {"scopes": scopes}
    if not _PLAN_SCOPES.issubset(scopes):
        return record
    expiry = tokens.get("expires_in")
    fields = ("access_token", "refresh_token")
    if (str(tokens.get("token_type", "")).lower() != "bearer"
            or type(expiry) is not int or expiry <= 0
            or any(not isinstance(tokens.get(key), str) or not tokens[key].strip() for key in fields)):
        raise ArvexError("OpenAI returned an incomplete ChatGPT token set.")
    return {**record, **{key: tokens[key] for key in fields}, "expires_at": time.time() + expiry}


def _available_models(token):
    models = _json_request(_RESOURCE + "/models", token=token).get("models")
    if not isinstance(models, list):
        raise ArvexError("OpenAI did not return a ChatGPT model list.")
    available = [model["slug"] for model in models if isinstance(model, dict) and model.get("visibility") == "list"
                 and isinstance(model.get("slug"), str) and model["slug"]]
    if not available:
        raise ArvexError("No models are available for this ChatGPT account.")
    return available


def _store(path):
    try:
        data = read_json(path)
    except FileNotFoundError:
        return {"host_id": "urn:uuid:" + str(uuid.uuid4()), "accounts": {}}
    if not isinstance(data.get("host_id"), str) or not isinstance(data.get("accounts"), dict):
        raise ArvexError("The saved ChatGPT connections could not be read.")
    return data


def _lock(directory):
    return FileLock(directory / "chatgpt.lock", timeout=30, mode=0o600)


def _save_connection(path, account, previous, record):
    with _lock(path.parent):
        store = _store(path)
        current = store["accounts"].get(account, {})
        if (current.get("client_id") != previous.get("client_id")
                or current.get("subject") != previous.get("subject")):
            raise ArvexError("The saved ChatGPT account changed during sign-in. Run setup again.")
        store["accounts"][account] = record
        write_json(path, store)


def connect(directory, account, model, show=print):
    if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", account):
        raise ArvexError("Use a ChatGPT account label of 1–48 letters, digits, underscores, or hyphens.")
    path = directory / "chatgpt.json"
    try:
        with _lock(directory):
            store = _store(path)
            if not path.exists():
                write_json(path, store)
            previous = store["accounts"].get(account, {})
        client_id, nonce, tokens = _authorize(store["host_id"], previous, show)
        claims = _identity(tokens.get("id_token"), client_id, nonce, previous.get("subject"))
        record = {"client_id": client_id, "subject": claims["sub"], "id_token": tokens["id_token"],
                  **_token_fields(tokens)}
        granted = "access_token" in record
        if granted:
            try:
                models = _available_models(record["access_token"])
                if model is not None and model not in models:
                    raise ArvexError("That model is unavailable for this ChatGPT account. Available: " + ", ".join(models))
            except ArvexError:
                if not previous:
                    _save_connection(path, account, previous, record)
                raise
            selected = model or previous.get("model")
            record["model"] = selected if selected in models else models[0]
        _save_connection(path, account, previous, record)
    except Timeout:
        raise ArvexError("The ChatGPT connection is busy. Try again shortly.") from None
    if not granted:
        raise ArvexError("ChatGPT plan usage was not granted. Rerun setup and approve plan usage in your browser.")
    show(f"Connected ChatGPT account {account} using {record['model']}.")


def credentials(directory, account):
    path = directory / "chatgpt.json"
    reconnect = f"Reconnect with arvex setup --chatgpt {account}."
    try:
        with _lock(directory):
            store = _store(path)
            record = store["accounts"].get(account, {})
            if "access_token" not in record or not _PLAN_SCOPES.issubset(record.get("scopes", [])):
                raise ArvexError("ChatGPT plan usage is unavailable. " + reconnect)
            if not record.get("model"):
                raise ArvexError("No ChatGPT model is selected. " + reconnect)
            if record["expires_at"] > time.time() + 60:
                return record["access_token"], record["model"]
            try:
                tokens = _exchange(grant_type="refresh_token", client_id=record["client_id"],
                                   refresh_token=record["refresh_token"])
            except OAuthError as error:
                if error.code not in _EXPIRED_REFRESH:
                    raise
                renewed = {"scopes": []}
            else:
                renewed = _token_fields(tokens, record)
            if "access_token" not in renewed:
                for field in ("access_token", "refresh_token", "id_token", "expires_at"):
                    record.pop(field, None)
            record.update(renewed)
            write_json(path, store)
            if "access_token" not in record:
                raise ArvexError("The ChatGPT connection is no longer authorized. " + reconnect)
            return record["access_token"], record["model"]
    except Timeout:
        raise ArvexError("The ChatGPT connection is busy. Try again shortly.") from None
