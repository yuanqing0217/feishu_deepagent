from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SKILLS_ROOT = Path(__file__).resolve().parents[1] / "skills"


@dataclass
class Skill:
    name: str
    system: str
    tools: list[dict[str, Any]]
    bind: Callable[[dict[str, Any]], dict[str, Callable[..., dict[str, Any]]]]


def load_skills() -> list[Skill]:
    skills: list[Skill] = []
    if not SKILLS_ROOT.is_dir():
        return skills
    for folder in sorted(SKILLS_ROOT.iterdir()):
        module_path = folder / "skill.py"
        if not folder.is_dir() or not module_path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(f"shuangxi_skill_{folder.name}", module_path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            print(f"skip skill {folder.name}: {exc}")
            continue
        readme = folder / "SKILL.md"
        extra = _readme_body(readme) if readme.is_file() else ""
        system = str(getattr(module, "SYSTEM", "") or "")
        if extra:
            system = f"{system}\n{extra}".strip()
        skills.append(
            Skill(
                name=str(getattr(module, "NAME", folder.name)),
                system=system,
                tools=list(getattr(module, "TOOLS", []) or []),
                bind=getattr(module, "bind"),
            )
        )
    return skills


def merge_tools(base: list[dict[str, Any]], skills: list[Skill]) -> list[dict[str, Any]]:
    merged = list(base)
    seen = {item["function"]["name"] for item in merged if item.get("function")}
    for skill in skills:
        for item in skill.tools:
            name = (item.get("function") or {}).get("name")
            if not name or name in seen:
                continue
            merged.append(item)
            seen.add(name)
    return merged


def _readme_body(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            return parts[2].strip()
    return text.strip()


def skill_system(skills: list[Skill]) -> str:
    parts = [skill.system.strip() for skill in skills if skill.system.strip()]
    return "\n\n".join(parts)
