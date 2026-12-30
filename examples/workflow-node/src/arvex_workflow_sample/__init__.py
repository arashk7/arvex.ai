"""Example of a data-only typed workflow node."""


def run(request):
    return {"value": request["settings"]["prefix"] + request["payload"]["inputs"]["value"]}
