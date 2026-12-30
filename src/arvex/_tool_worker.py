"""Child entry point for one invocation of a registered Python function."""

import json
import os
from pathlib import Path
import sys


def main():
    request = json.load(sys.stdin)
    try:
        module = {"__name__": "__arvex_tool__", "__file__": request["file"]}
        exec(compile(request["source"], request["file"], "exec"), module)
        function = module[request["function"]]
        result = function(workspace=Path(request["workspace"]), **request["arguments"])
        encoded = json.dumps({"result": result}, ensure_ascii=True, allow_nan=False)
    except (FileNotFoundError, NotADirectoryError, PermissionError, ValueError) as error:
        encoded = json.dumps({"error": str(error)[:2000] or type(error).__name__})
    except Exception as error:
        encoded = json.dumps({"error": f"The Python function failed ({type(error).__name__})."})
    if len(encoded) > 24_000:
        encoded = '{"error":"The Python tool result exceeded its output limit."}'
    with os.fdopen(int(sys.argv[1]), "w", encoding="utf-8") as protocol:
        protocol.write(encoded)


if __name__ == "__main__":
    main()
