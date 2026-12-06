"""Save and reload temporary configuration with a dummy credential."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from arvex_server import load_credentials, setup


with TemporaryDirectory() as directory:
    config = setup(Path(directory) / "config", api_key="example-only")
    setup(config, model="gpt-4.1-mini")
    assert json.loads((config / "config.json").read_text())["credentials"]["openai_api_key"] == "example-only"
    print("Shared config created and credential loaded:", bool(load_credentials(config).get("openai_api_key")))
