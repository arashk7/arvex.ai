"""Control when the core loop stops or runs its next validated step."""

from arvex.plugin import Request


def run(request: Request):
    state = request["payload"]
    if state["operation"] != "final" and state["step"] >= int(request["settings"].get("stop_after", 8)):
        return {"decision": "stop", "message": "The configured iteration limit was reached."}
    return {"decision": "continue"}
