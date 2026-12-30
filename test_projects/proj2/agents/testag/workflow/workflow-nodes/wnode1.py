"""A reusable Arvex workflow node that adds a prefix to text."""

NODE = {
    "api_version": 1,
    "name": 'wnode1',
    "version": "0.1.0",
    "label": 'test wnode1',
    "inputs": {"value": "string"},
    "outputs": {"value": "string"},
    "settings": {
        "type": "object",
        "properties": {"prefix": {"type": "string", "title": "Prefix", "default": ""}},
        "additionalProperties": False,
    },
}


def run(request):
    """Read inputs by port name and return a dictionary of output port values."""
    text = request["payload"]["inputs"]["value"]
    prefix = request["settings"].get("prefix", "")
    return {"value": prefix + text}
