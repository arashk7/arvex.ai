# Dependency licenses

Arvex is Apache-2.0. The dependency review covers the files pinned in `web/package-lock.json` and `uv.lock`, including transitive and platform-specific entries.

| Manifest | Reviewed licenses |
| --- | --- |
| Frontend and build tools | MIT, ISC, BSD-3-Clause, Apache-2.0 |
| Python | MIT, MIT-0, BSD-3-Clause, Apache-2.0, and PSF-2.0. The Windows-only pywin32 distribution identifies PSF and includes separately licensed components, including BSD, MIT, and LGPL terms. |

The canvas uses the MIT-licensed `@xyflow/react` 12.10.2. The frontend build checks license metadata for every locked npm dependency against the reviewed allowlist. It also ships notices for dependencies included in the browser bundle. [React Flow source and license](https://github.com/xyflow/xyflow)

The Python source editor uses MIT-licensed CodeMirror 6 and its Python language package. The editor runs in the browser from the bundled workbench assets. [CodeMirror license](https://github.com/codemirror/view/blob/main/LICENSE) · [Python language package](https://github.com/codemirror/lang-python)

Python license information was checked against release metadata for the exact locked versions. Review the license files from upstream when updating Python dependencies. [MCP SDK](https://github.com/modelcontextprotocol/python-sdk) · [httpx2-jsfetch release](https://pypi.org/project/httpx2-jsfetch/1.0/) · [pywin32 release](https://pypi.org/project/pywin32/312/)
