"""Suggest an available model tier for the request."""

from arvex.plugin import Request


def run(request: Request):
    task = request["payload"]
    settings = request["settings"]
    tier = settings.get("tier", "advanced")
    keyword = str(settings.get("keyword", "audit")).casefold()
    return tier if keyword and keyword in task["message"].casefold() and tier in task["tiers"] else None
