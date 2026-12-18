"""Read a single local GitHub Actions target. Tool inputs cannot change it."""

import os
from datetime import datetime
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    repository: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9._-]*$")
    workflow: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9._-]*\.ya?ml$")
    preview_host: str = Field(pattern=rf"^{LABEL}(?:\.{LABEL})+$", max_length=253)
    start: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    database: Path
    report: Path

    @property
    def grant(self):
        return self.database.parent / "preview.stream.json"

    @property
    def repo_url(self):
        return f"https://github.com/{self.repository}"

    def target(self):
        return self.model_dump(exclude={"database", "report"})


@cache
def settings():
    path = Path(os.environ.get("MP_PREVIEW_CONFIG", Path.home() / ".config/mp/preview.json"))
    try:
        if not path.is_absolute() or path.stat().st_mode & 0o077:
            raise ValueError
        cfg = Settings.model_validate_json(path.read_bytes())
        datetime.strptime(cfg.start, "%Y-%m-%dT%H:%M:%SZ")
        if not cfg.database.is_absolute() or not cfg.report.is_absolute():
            raise ValueError
    except (ValueError, OSError):
        raise ValueError("Invalid preview configuration. Check fields, absolute paths and file mode 0600.") from None
    files = [path, cfg.grant, cfg.database, cfg.report, cfg.database.parent / "baseline.md"]
    if len({p.resolve() for p in files}) != len(files):
        raise ValueError("Keep settings, database, report and baseline paths distinct.")
    return cfg
