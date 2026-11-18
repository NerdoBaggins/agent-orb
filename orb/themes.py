"""Orb themes: a folder with theme.json and two optional stylesheets,
orb.css for the orb's controls and panels.css for every panel. Discovery is the user's theme_dirs, then
~/.config/orb/themes/<name>/, then the plugin's built-ins; anything unknown or broken falls back to `default` with the reason kept."""
import json
from dataclasses import dataclass, field
from pathlib import Path

from orb import PLUGIN_ROOT
from orb.pages import PageError, folders_in, listing, plain_name, reachable_folder
from orb.config import SAFE_CSS_VALUE, SECTION_KEYS, ConfigError, credential_keys, validate_types
from orb.state import config_root

DEFAULT = "default"
BUILTIN_DIR = PLUGIN_ROOT / "themes"
# The tokens a theme may set, each written into both pages as --orb-<name>. The defaults live in web/orb.css and
# web/panel.css, so a theme names only what it changes.
TOKENS = ("stage", "bg", "surface", "fg", "dim", "accent", "line", "edge", "ok", "warn", "err", "font", "display", "mono")
SHEETS = ("orb.css", "panels.css")


@dataclass
class Theme:
    name: str
    version: str
    path: Path
    description: str = ""
    tokens: dict[str, str] = field(default_factory=dict)
    skin: str | None = None
    tts: dict | None = None
    sheets: tuple[str, ...] = ()
    fallback_reason: str | None = None

    def describe(self) -> dict:
        return {"name": self.name, "version": self.version, "description": self.description, "skin": self.skin,
                "sheets": list(self.sheets), "fallback_reason": self.fallback_reason}


class ThemeError(ValueError):
    pass


def theme_dirs(home: Path, named: list[Path] = ()) -> list[Path]:
    return [*named, config_root(home) / "themes", BUILTIN_DIR]


def validate(folder: Path) -> Theme:
    manifest = folder / "theme.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError:
        raise ThemeError(f"{folder} has no theme.json")
    except json.JSONDecodeError as e:
        raise ThemeError(f"{manifest} is not valid JSON: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not isinstance(data.get("version"), str):
        raise ThemeError(f"{manifest} needs a string name and a string version")
    description = data.get("description", "")
    if not isinstance(description, str):
        raise ThemeError(f"{manifest}: description must be a string")
    tokens = data.get("tokens", {})
    if not isinstance(tokens, dict):
        raise ThemeError(f"{manifest}: tokens must be an object")
    for name, value in tokens.items():
        if name not in TOKENS:
            raise ThemeError(f"{manifest}: unknown token {name!r}; the tokens are {', '.join(TOKENS)}")
        if not isinstance(value, str) or not SAFE_CSS_VALUE.match(value):
            raise ThemeError(f"{manifest}: token {name!r} must be a CSS value without ; {{ }} < > or \\")
    skin = data.get("skin")
    if skin is not None and not (isinstance(skin, str) and skin):
        raise ThemeError(f"{manifest}: skin must be a skin's name")
    tts = data.get("tts")
    if tts is not None:
        validate_tts(tts, manifest)
    sheets = tuple(sheet for sheet in SHEETS if (folder / sheet).is_file())
    return Theme(data["name"], data["version"], folder, description, dict(tokens), skin, tts, sheets)


def validate_tts(tts, manifest: Path) -> None:
    if not isinstance(tts, dict) or not isinstance(tts.get("engine"), str) or not tts["engine"]:
        raise ThemeError(f"{manifest}: tts must be an object naming an engine")
    for key in SECTION_KEYS["tts"]:
        if key != "engine" and key in tts:
            raise ThemeError(f"{manifest}: tts.{key} is the user's choice, not a theme's")
    secrets = credential_keys(tts, "tts.")
    if secrets:
        raise ThemeError(f"{manifest} must not hold credentials; remove {', '.join(secrets)}")
    try:
        validate_types({"tts": tts}, str(manifest))
    except ConfigError as e:
        raise ThemeError(str(e))


def available(home: Path, named: list[Path] = ()) -> list[str]:
    """Every theme that loads under its own name, the default first, then by name; a name in the user's folder
    shadows a built-in."""
    names = {folder.name for folder in folders_in(theme_dirs(home, named))[0]}
    loads = []
    for name in names:
        try:
            if find(name, home, named).name == name:
                loads.append(name)
        except ThemeError:
            pass
    return sorted(loads, key=lambda n: (n != DEFAULT, n))


def find(name: str, home: Path, named: list[Path] = ()) -> Theme:
    if not plain_name(name):
        raise ThemeError(f"theme name {name!r} is not a plain folder name (lowercase letters, digits, - or _)")
    looked = []
    for root in theme_dirs(home, named):
        folder = root / name
        try:
            listing(root)
        except PageError as e:
            looked.append(str(e))
            continue
        if reachable_folder(folder):
            return validate(folder)
        looked.append(str(folder))
    raise ThemeError(f"no theme named {name!r}; looked in {', '.join(looked)}")


def select(name: str, home: Path, named: list[Path] = ()) -> Theme:
    """The requested theme, or `default` with the reason when the request cannot be honoured."""
    try:
        return find(name, home, named)
    except ThemeError as e:
        if name == DEFAULT:
            raise
        theme = find(DEFAULT, home, named)
        theme.fallback_reason = str(e)
        return theme


def root_rule(tokens: dict) -> str:
    if not tokens:
        return ""
    return ":root { " + " ".join(f"--orb-{name}: {value};" for name, value in tokens.items()) + " }"


def token_css(theme: Theme) -> str:
    """The theme's tokens as a :root rule, written after the page's own defaults so they win."""
    return root_rule(theme.tokens)


def look_css(look: dict) -> str:
    """The user's changes to the base look, written before any theme's tokens so a theme still wins."""
    return root_rule({key.replace("_", "-"): value for key, value in look.items()})


def theme_file(theme: Theme, relative: str) -> Path | None:
    """A file inside the theme's folder, or None for a path that leaves it."""
    root = theme.path.resolve()
    try:
        path = (root / relative).resolve()
    except OSError:
        return None
    return path if path.is_file() and root in path.parents else None
