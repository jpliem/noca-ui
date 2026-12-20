"""Settings of the NOCA UI: one JSON file, and one file per secret. Everything here can change while it runs."""
import json
import os
import re
import secrets
import threading
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path(os.environ.get("NOCA_UI_CONFIG") or Path.home() / ".config/noca-ui")
MODES = ("careful", "all", "none")
EFFORTS = ("", "low", "medium", "high", "omit")  # "" keeps what NOCA sends; "omit" is for models that refuse the option.
MAX_RULES, MAX_IDEAS, MAX_SECRET = 4000, 8, 4096
RULES = """For PDF, make an Office file and convert it with soffice --headless --convert-to pdf. On slides use at most 5 short bullets of up to 8 words, in 24 pt or smaller, so that nothing is cut off.
Do not sign in, buy, send or delete anything unless the request asks for it. If a captcha or robot check appears, do not try to solve it: stop and report it."""
IDEAS = ("Find today's weather in Tokyo and save a 5-day forecast in an Excel file",
         "Make a 5-slide PowerPoint that explains what a server rack is",
         "Write a one-page Word document: checklist before a site visit")


@dataclass(frozen=True)
class Settings:
    model_url: str = "http://127.0.0.1:11434/v1"
    model_name: str = ""
    model_label: str = ""
    reasoning_effort: str = ""
    default_mode: str = "careful"
    rules: str = RULES
    ideas: tuple[str, ...] = IDEAS
    sandbox: str = "agent"
    vm_ssh: str = "noca-vm"
    files_dir: str = "/home/noca/Documents/tasks"
    desktop_url: str = "http://localhost:6080"

    @property
    def label(self) -> str:
        return self.model_label or self.model_name or "the agent"


def web_address(value: str, what: str, bare: bool = False) -> str:
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query or parts.fragment \
            or re.search(r"[\s;,'\"]", value.strip()):
        raise ValueError(f"{what} must look like http://host:port")
    parts.port  # Raises ValueError when it is not a port number.
    path = parts.path.rstrip("/")
    if bare and path:
        raise ValueError(f"{what} must not have a path")
    return f"{parts.scheme}://{parts.netloc}{path}"


def checked(values: dict) -> Settings:
    """Settings from untrusted values. Raises ValueError with a message for the person."""
    known = {f.name for f in fields(Settings)}
    if unknown := set(values) - known:
        raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}")
    ideas = values.get("ideas", IDEAS)
    texts = {k: v for k, v in values.items() if k != "ideas"}
    if not all(isinstance(v, str) for v in texts.values()) or not isinstance(ideas, (list, tuple)) or not all(isinstance(i, str) for i in ideas):
        raise ValueError("A setting has the wrong type.")
    s = replace(Settings(), **{k: v.strip() for k, v in texts.items()}, ideas=tuple(i.strip() for i in ideas if i.strip())[:MAX_IDEAS])
    url = web_address(s.model_url, "Model address")
    s = replace(s, model_url=url if urlsplit(url).path else url + "/v1", desktop_url=web_address(s.desktop_url, "Desktop address", bare=True))
    rules = (
        (len(s.model_name) <= 200 and len(s.model_label) <= 60, "The model name is too long."),
        (s.reasoning_effort in EFFORTS, "Unknown thinking level."),
        (s.default_mode in MODES, "Unknown permission."),
        (len(s.rules) <= MAX_RULES, f"Standing instructions can have up to {MAX_RULES} characters."),
        (all(len(i) <= 300 for i in s.ideas), "An example request is too long."),
        (re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", s.sandbox), "The sandbox name has lowercase letters, digits and hyphens."),
        (re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", s.vm_ssh), "The VM must be an ssh destination such as noca@192.168.1.50."),
        (re.fullmatch(r"(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+", s.files_dir), "The folder must be a full path without spaces."),
    )
    for good, problem in rules:
        if not good:
            raise ValueError(problem)
    return s


def origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


class Store:
    """The current settings. Secrets are only written by the page, never sent back to it."""

    def __init__(self, folder: Path = CONFIG) -> None:
        self.folder, self._lock = folder, threading.Lock()
        path = folder / "settings.json"
        self.now = checked(json.loads(path.read_text())) if path.exists() else Settings()

    def save(self, values: dict, model_key: str | None = None, vnc_password: str | None = None) -> Settings:
        """None keeps a secret; an empty text removes it."""
        with self._lock:
            new = checked({**asdict(self.now), **values})
            for secret in (model_key, vnc_password):
                if secret is not None and (not isinstance(secret, str) or len(secret) > MAX_SECRET or re.search(r"[\x00-\x1f]", secret)):
                    raise ValueError("A key or password must be one line of text.")
            if model_key is None and origin(new.model_url) != origin(self.now.model_url):
                model_key = ""  # A saved key must never go to another server.
            if model_key is not None:
                self._write("model.key", model_key.strip())
            if vnc_password is not None:
                self._write("vnc.pass", vnc_password.strip())
            self._write("settings.json", json.dumps(asdict(new), indent=2) + "\n")
            self.now = new
            return new

    def secret(self, name: str) -> str:
        path = self.folder / name
        return path.read_text().strip() if path.exists() else ""

    def token(self, name: str) -> str:
        """A random secret, made on first use."""
        if not self.secret(name):
            self._write(name, secrets.token_urlsafe(32))
        return self.secret(name)

    def permissions(self) -> dict[str, str]:
        """The permission of each task, kept so that a restart does not ask about everything again."""
        try:
            saved = json.loads((self.folder / "permissions.json").read_text())
        except (OSError, ValueError):
            return {}
        return {str(k): str(v) for k, v in saved.items()} if isinstance(saved, dict) else {}

    def save_permissions(self, permissions: dict[str, str]) -> None:
        self._write("permissions.json", json.dumps(permissions))

    def cleared(self) -> frozenset[str]:
        """Chats that are no longer in the list. NOCA keeps its own records of them."""
        try:
            saved = json.loads((self.folder / "cleared.json").read_text())
        except (OSError, ValueError):
            return frozenset()
        return frozenset(map(str, saved)) if isinstance(saved, list) else frozenset()

    def save_cleared(self, threads: frozenset[str]) -> None:
        self._write("cleared.json", json.dumps(sorted(threads)))

    def for_page(self) -> dict:
        return {**asdict(self.now), "has_key": bool(self.secret("model.key")), "has_vnc_password": bool(self.secret("vnc.pass")),
                "cleared": len(self.cleared())}

    def _write(self, name: str, text: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        new = self.folder / (name + ".new")
        new.unlink(missing_ok=True)
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(text)
        new.replace(self.folder / name)


STORE = Store()
