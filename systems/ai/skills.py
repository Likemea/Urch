# systems/ai/skills.py
"""Startup-cached registry of built-in agent skills with progressive disclosure."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parent / "skills"


@dataclass(frozen=True)
class BuiltinSkill:
    name: str
    description: str
    body: str
    path: Path


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Parse minimal YAML frontmatter (`name` and `description`) from a skill markdown file."""
    text = raw_text.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text.strip()

    lines = text.splitlines()
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text.strip()

    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        clean_key = key.strip().lower()
        clean_val = val.strip().strip('"').strip("'")
        if clean_key and clean_val:
            meta[clean_key] = clean_val

    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


class SkillRegistry:
    """In-memory cache of built-in skills loaded once from `systems/ai/skills/`."""

    def __init__(self, skills_dir: Path = SKILLS_DIR) -> None:
        self._skills_dir = skills_dir
        self._skills: dict[str, BuiltinSkill] = {}
        self.reload()

    def reload(self) -> None:
        loaded: dict[str, BuiltinSkill] = {}
        if self._skills_dir.is_dir():
            candidates = sorted(self._skills_dir.glob("*/SKILL.md")) + sorted(
                self._skills_dir.glob("*.md")
            )
            for path in candidates:
                if not path.is_file():
                    continue
                try:
                    raw = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                meta, body = _parse_frontmatter(raw)
                name = (
                    (
                        meta.get("name")
                        or (path.parent.name if path.name.upper() == "SKILL.MD" else path.stem)
                    )
                    .strip()
                    .lower()
                )
                description = meta.get("description", "").strip()
                if not name or not description or not body:
                    continue
                loaded[name] = BuiltinSkill(
                    name=name,
                    description=description,
                    body=body,
                    path=path,
                )
        self._skills = dict(sorted(loaded.items()))

    def list_skills(self) -> list[BuiltinSkill]:
        return list(self._skills.values())

    def names(self) -> list[str]:
        return list(self._skills.keys())

    def get(self, name: str) -> BuiltinSkill | None:
        key = str(name or "").strip().lower()
        return self._skills.get(key)

    def format_index(self) -> str:
        """Return a deterministic, cache-stable frontmatter index for `<system_policy>`."""
        if not self._skills:
            return ""
        lines = [
            "<available_skills>",
            "MANDATORY: If any skill below matches the user's request, you MUST call load_skill(name) FIRST before calling any other tool. Do not load skills for simple chat or general knowledge questions.",
        ]
        for skill in self._skills.values():
            lines.append(f"- {skill.name}: {skill.description}")
        lines.append("</available_skills>")
        return "\n".join(lines)


skill_registry = SkillRegistry()
