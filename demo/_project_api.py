"""Run a temporary project's API for the client demos."""

from contextlib import contextmanager
from io import StringIO

from arvex_server.server import project_client, serve_project


@contextmanager
def project_api(project, *, demo=False):
    with serve_project(project, host="127.0.0.1", port=0, demo=demo, output=StringIO()):
        yield project_client(project)
