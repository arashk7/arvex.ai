"""Optional desktop control for agents through Vexpilot, a separate project."""

from .settings import ArvexError


_MISSING = ("Desktop control needs Vexpilot, a separate project. Install it in the Python environment that runs Arvex, "
            "for example with: uv pip install /path/to/vexpilot")
PARAMETERS = {"type": "object", "properties": {"commands": {"type": "string"}}, "required": ["commands"], "additionalProperties": False}


def _vexpilot():
    try:
        import vexpilot
    except ImportError:
        raise ArvexError(_MISSING) from None
    return vexpilot


def instructions():
    try:
        return _vexpilot().INSTRUCTIONS
    except ArvexError as error:
        return f"The desktop tool does not work yet. If the request needs it, tell the user: {error}"


def described(commands):
    """The commands as a log may show them, without typed text."""
    try:
        vexpilot = _vexpilot()
        return "; ".join(vexpilot.describe(command) for command in vexpilot.parse_commands(commands))
    except Exception:  # The run reports the actual problem when it uses the tool.
        return "(unreadable)"


class Desktop:
    """One Vexpilot session for one run. Nothing is started before the first command."""

    def __init__(self, task, **options):
        self.task, self.options, self.session = task, options, None

    @property
    def waited(self):
        return self.session.waited if self.session else 0.0

    def act(self, commands):
        vexpilot = _vexpilot()
        if self.session is None:
            self.session = vexpilot.Desktop(self.task, **self.options)
        try:
            return self.session.act(commands)
        except vexpilot.VexpilotError as error:
            raise ArvexError(str(error)) from error

    def observation(self, screen):
        return self.session.observation(screen)

    def close(self):
        if self.session is not None:
            self.session.close()
