"""Allow, deny, or pause a request for human approval."""

from arvex.plugin import Request


def run(request: Request):
    phrase = str(request["settings"].get("review_phrase", "needs review")).casefold()
    message = request["payload"]["message"].casefold()
    return {"decision": "approve" if phrase and phrase in message else "allow"}
