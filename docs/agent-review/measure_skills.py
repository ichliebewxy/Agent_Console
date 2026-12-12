"""Compare catalog size with a hypothetical full-text prompt. Counts characters."""

import json
import shutil
from pathlib import Path

from _offline import offline_workspace

SKILLS = ("agent-builder", "code-review", "mcp-builder", "opencli", "pdf")


def measure(root):
    base = Path(__file__).resolve().parents[2] / "agent_workspace" / "skills"
    source_chars = 0
    for skill in SKILLS:
        source = base / skill / "SKILL.md"
        target = root / "skills" / skill / "SKILL.md"
        target.parent.mkdir(parents=True)
        shutil.copyfile(source, target)
        source_chars += len(target.read_text(encoding="utf-8"))

    from skill_service import SkillRegistry

    registry = SkillRegistry(root / "skills")
    catalog = registry.catalog(max_chars=8000)
    if registry.errors() or registry.names != SKILLS or "catalog truncated" in catalog:
        raise RuntimeError("The five fixed skills must be visible without truncation")
    return {
        "skills": registry.names,
        "manifest_chars": source_chars,
        "catalog_chars": len(catalog),
        "difference_pct": round(100 * (1 - len(catalog) / source_chars), 2),
    }


if __name__ == "__main__":
    with offline_workspace() as directory:
        print(json.dumps(measure(directory)))
