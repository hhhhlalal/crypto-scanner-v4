"""Exercise malformed native configuration using disposable project fixtures."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_codex_agents import COMPANY_ROLES, WORKFLOW_FILES, tomllib, validate_project


@unittest.skipIf(tomllib is None, "Native TOML validation requires Python 3.11+")
class NativeAgentValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write(".codex/config.toml", "[agents]\nenabled = true\nmax_concurrent_threads_per_session = 3\n")
        for name in COMPANY_ROLES:
            self.write(f".codex/agents/{name}.toml", self.role(name))
        for relative in WORKFLOW_FILES:
            self.write(relative, "fixture\n")

    def write(self, relative: str, text: str):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    @staticmethod
    def role(name: str) -> str:
        return f'name = "{name}"\ndescription = "Role"\ndeveloper_instructions = "Read source"\n'

    def test_valid_config_and_future_role_options_are_accepted(self):
        self.write(".codex/agents/engineer.toml", self.role("engineer") + 'model = "example-model"\nmodel_reasoning_effort = "high"\n')
        self.assertEqual(validate_project(self.root), [])

    def test_malformed_toml_is_reported_without_crashing(self):
        self.write(".codex/agents/engineer.toml", 'name = "unterminated\n')
        errors = validate_project(self.root)
        self.assertTrue(any("engineer.toml:" in error for error in errors))
        self.assertTrue(any("Missing company roles: engineer" in error for error in errors))

    def test_duplicate_identity_and_filename_mismatch_are_reported(self):
        self.write(".codex/agents/extra.toml", self.role("engineer"))
        errors = validate_project(self.root)
        self.assertTrue(any("duplicate role name" in error for error in errors))
        self.assertTrue(any("must match filename" in error for error in errors))

    def test_invalid_utf8_is_reported_without_crashing(self):
        (self.root / ".codex/agents/engineer.toml").write_bytes(b"\xff\xfeinvalid")
        self.assertTrue(any("engineer.toml:" in error for error in validate_project(self.root)))

    def test_required_fields_must_be_nonempty_strings(self):
        for fields in ('name = 1', 'description = " "', 'developer_instructions = ["read"]'):
            with self.subTest(fields=fields):
                original = self.role("engineer").splitlines()
                key = fields.split(" = ")[0]
                self.write(".codex/agents/engineer.toml", "\n".join(line for line in original if not line.startswith(key + " = ")) + "\n" + fields + "\n")
                self.assertTrue(any(f"{key} must be a non-empty string" in error for error in validate_project(self.root)))

    def test_invalid_concurrency_values_are_reported(self):
        for value in ("true", "0", "-1", '"3"'):
            with self.subTest(value=value):
                self.write(".codex/config.toml", f"[agents]\nenabled = true\nmax_concurrent_threads_per_session = {value}\n")
                self.assertTrue(any("must be a positive integer" in error for error in validate_project(self.root)))

    def test_disabled_or_missing_agent_settings_are_reported(self):
        for content in ("", "[agents]\nenabled = false\nmax_concurrent_threads_per_session = 3\n"):
            with self.subTest(content=content):
                self.write(".codex/config.toml", content)
                self.assertTrue(any("agents" in error for error in validate_project(self.root)))

    def test_invalid_sandbox_and_legacy_model_alias_are_reported(self):
        self.write(".codex/agents/engineer.toml", self.role("engineer") + 'sandbox_mode = []\nmodel = "inherit"\n')
        errors = validate_project(self.root)
        self.assertTrue(any("invalid sandbox_mode" in error for error in errors))
        self.assertTrue(any("omit model to inherit" in error for error in errors))

    def test_missing_role_and_workflow_files_are_reported(self):
        (self.root / ".codex/agents/architect.toml").unlink()
        (self.root / "AGENTS.md").unlink()
        errors = validate_project(self.root)
        self.assertTrue(any("Missing company roles: architect" in error for error in errors))
        self.assertIn("Missing workflow file: AGENTS.md", errors)


if __name__ == "__main__":
    unittest.main()
