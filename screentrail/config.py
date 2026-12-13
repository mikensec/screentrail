"""Configuration: defaults, overridable by <home>/config.json."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


def home_dir() -> Path:
    return Path(os.environ.get("SCREENTRAIL_HOME", Path.home() / ".screentrail")).expanduser()


DEFAULT_AGENT_PATTERNS = [
    # case-insensitive regexes matched against the *program name* of each process:
    # the executable's basename, or for interpreters (node, python, bash, npx, uvx, ...) the
    # script/module they run. Extensions like .exe/.js/.py are stripped first.
    r"^claude$", r"^codex$", r"^aider$", r"^gemini$", r"^cursor-agent$", r"^opencode$",
    r"^goose$", r"^amp$", r"^copilot$", r"^pi$",
]

DEFAULT_EXCLUDED_APPS = [
    # active-window app/title substrings (case-insensitive) that are never captured
    "1password", "bitwarden", "keepass", "lastpass", "dashlane", "keychain access",
]


@dataclass
class Config:
    # screen
    screen_enabled: bool = True
    screen_interval: float = 2.0        # seconds between screenshots
    screen_monitor: int = 0             # 0 = all monitors stitched, 1..n = a single monitor
    screen_max_width: int = 1920        # downscale wider captures
    screen_jpeg_quality: int = 70
    screen_change_threshold: float = 0.01  # % of pixels (at 1/4 scale) that must change to keep a frame
    ocr: str = "auto"                   # "auto" (use tesseract if installed), "on", "off"
    ocr_lang: str = "eng"               # tesseract language(s), e.g. "eng+spa"
    ocr_band_height: int = 216          # px per cached band; 0 = OCR whole frame every time
    # keyboard
    keys_enabled: bool = True
    keys_idle_flush: float = 5.0        # seconds of no typing before a chunk is saved
    # shell
    shell_enabled: bool = True
    # processes / agents
    agents_enabled: bool = True
    agents_interval: float = 2.0
    # "auto": Linux kernel process events when running as root (sees every command an
    # agent spawns, even millisecond ones), otherwise polling. "poll" or "kernel" to force.
    agents_backend: str = "auto"
    agent_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_AGENT_PATTERNS))
    track_agent_children: bool = True   # log commands that agents spawn
    agent_hooks_enabled: bool = True    # ingest events from `strail agent-hook install`
    agent_hook_output_chars: int = 2000  # stdout/stderr kept per agent tool call (0 = none)
    # privacy
    excluded_apps: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDED_APPS))
    # retention
    retention_days: int = 30

    @property
    def home(self) -> Path:
        return home_dir()

    @property
    def db_path(self) -> Path:
        return self.home / "screentrail.db"

    @property
    def frames_dir(self) -> Path:
        return self.home / "frames"

    @property
    def shell_log(self) -> Path:
        return self.home / "shell.log"

    @property
    def pause_file(self) -> Path:
        return self.home / "PAUSED"

    def is_paused(self) -> bool:
        return self.pause_file.exists()

    def is_excluded(self, app: str, title: str) -> bool:
        hay = f"{app} {title}".lower()
        return any(x.lower() in hay for x in self.excluded_apps)


def load_config() -> Config:
    cfg = Config()
    path = home_dir() / "config.json"
    if path.exists():
        data = json.loads(path.read_text())
        for k, v in data.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
    cfg.home.mkdir(parents=True, exist_ok=True)
    cfg.frames_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def write_default_config() -> Path:
    path = home_dir() / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(asdict(Config()), indent=2))
    return path
