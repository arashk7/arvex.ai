"""Supply bounded reference text before the model runs."""

from arvex.plugin import Request


def run(request: Request):
    return str(request["settings"].get("text", ""))[:4000]
