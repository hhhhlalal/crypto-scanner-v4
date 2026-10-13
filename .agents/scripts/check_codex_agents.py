#!/usr/bin/env python3
"""Offline validation of project-native Codex role files (Python 3.11+)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10 can still compile this development tool.
    tomllib = None  # type: ignore[assignment]


COMPANY_ROLES = frozenset({
    "tech_lead", "architect", "engineer", "reviewer_qa", "knowledge_curator",
})
REQUIRED_FIELDS = ("name", "description", "developer_instructions")
SANDBOX_MODES = {"read-only", "workspace-write", "danger-full-access"}
WORKFLOW_FILES = (
    "AGENTS.md",
    "docs/CODEX_AGENTS.md",
    ".agents/skills/crypto-company/SKILL.md",
    ".agents/skills/crypto-company/agents/openai.yaml",
)


def validate_project(root: Path) -> list[str]:
    """Return actionable errors without modifying files or invoking Codex."""
    if tomllib is None:
        return ["Native Codex configuration checks require Python 3.11+ (tomllib)."]
    root = Path(root).resolve()
    errors: list[str] = []

    def load(relative: Path) -> dict | None:
        try:
            with (root / relative).open("rb") as source:
                return tomllib.load(source)
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
            errors.append(f"{relative.as_posix()}: {exc}")
            return None

    config = load(Path(".codex/config.toml"))
    if config is not None:
        agents = config.get("agents")
        if not isinstance(agents, dict):
            errors.append(".codex/config.toml: missing [agents] table")
        else:
            if agents.get("enabled") is not True:
                errors.append(".codex/config.toml: agents.enabled must be true for this team")
            limit = agents.get("max_concurrent_threads_per_session")
            if type(limit) is not int or limit < 1:
                errors.append(".codex/config.toml: max_concurrent_threads_per_session must be a positive integer")

    seen: set[str] = set()
    for path in sorted((root / ".codex/agents").glob("*.toml")):
        relative = path.relative_to(root)
        data = load(relative)
        if data is None:
            continue
        for field in REQUIRED_FIELDS:
            value = data.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{relative.as_posix()}: {field} must be a non-empty string")
        name = data.get("name")
        if isinstance(name, str) and name.strip():
            if name != path.stem:
                errors.append(f"{relative.as_posix()}: name {name!r} must match filename {path.stem!r}")
            if name in seen:
                errors.append(f"{relative.as_posix()}: duplicate role name {name!r}")
            seen.add(name)
        sandbox = data.get("sandbox_mode")
        if sandbox is not None and (
            not isinstance(sandbox, str) or sandbox not in SANDBOX_MODES
        ):
            errors.append(f"{relative.as_posix()}: invalid sandbox_mode {sandbox!r}")
        if data.get("model") == "inherit":
            errors.append(f"{relative.as_posix()}: omit model to inherit; 'inherit' is not a model ID")
    missing = COMPANY_ROLES - seen
    if missing:
        errors.append("Missing company roles: " + ", ".join(sorted(missing)))
    for relative in WORKFLOW_FILES:
        if not (root / relative).is_file():
            errors.append(f"Missing workflow file: {relative}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    errors = validate_project(args.path)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("Native Codex configuration validated; five company roles and workflow files present.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
