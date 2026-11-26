"""Bounded HTTP requests with redacted errors and no credential-bearing redirects."""

import json
import urllib.error
import urllib.parse
import urllib.request

from .security import ArasError


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, payload=None, headers=None, form=False, timeout=45):
    data = None
    headers = dict(headers or {})
    if payload is not None:
        data = urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        return urllib.request.build_opener(NoRedirect).open(req, timeout=timeout)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        if status in (401, 403):
            raise ArasError(f"Remote service denied access (HTTP {status}). Check account authorization.") from None
        if status == 429:
            raise ArasError("Remote usage or rate limit reached (HTTP 429). Try again later.") from None
        raise ArasError(f"Remote request failed (HTTP {status}); credentials and response body were withheld.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ArasError("Network request failed or timed out. Check connectivity and retry.") from None


def json_request(*args, **kwargs):
    with request(*args, **kwargs) as response:
        raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ArasError("Remote response exceeded the size limit.")
        try:
            return json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise ArasError("Remote service returned invalid JSON.") from None
