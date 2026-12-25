"""Select which previous exchanges can enter the model context."""

from arvex.plugin import Request


def run(request: Request):
    count = request["payload"]["turn_count"]
    keep = max(0, int(request["settings"].get("keep", 4)))
    return list(range(max(0, count - keep), count))
