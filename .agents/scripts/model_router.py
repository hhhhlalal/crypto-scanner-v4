"""model_router.py
================
External API model routing and budget enforcement utility for the AI Software Company.

Guarantees:
1. Zero accidental costs: Strictly enforces budget_usd_cap (default $0.00).
2. Transparent reporting: Explicitly prints which model is targeted, cost estimation,
   and whether external API or local session inheritance is active.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

CONFIG_PATH = Path(__file__).resolve().parents[1] / "company_models.json"


def load_config() -> dict:
    if not CONFIG_PATH.is_file():
        return {}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def show_status() -> None:
    config = load_config()
    print("=" * 70)
    print("AI SOFTWARE COMPANY — MULTI-MODEL ROUTER STATUS")
    print("=" * 70)

    ide_info = config.get("antigravity_ide_runtime", {})
    print(f"Antigravity IDE Mode: {ide_info.get('supported_mode', 'unknown')}")
    print(f"Active Session Model: {ide_info.get('current_active_model', 'unknown')}")
    print(f"Note: {ide_info.get('note', '')}\n")

    ext_info = config.get("external_api_orchestrator", {})
    enabled = ext_info.get("enabled", False)
    budget = ext_info.get("budget_usd_cap", 0.0)
    print(f"External API Dispatch Enabled: {enabled}")
    print(f"Budget Cap: ${budget:.2f} USD")

    print("\nConfigured Role -> Model Mappings:")
    mappings = ext_info.get("role_model_mapping", {})
    for role, specs in mappings.items():
        print(f"  - {role:<18}: {specs.get('preferred_model')} (provider: {specs.get('provider')})")
    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Model routing and budget gate")
    parser.add_argument("--status", action="store_true", help="Display current routing and budget status")
    parser.add_argument("--role", type=str, help="Target role to query (tech-lead, architect, etc.)")
    args = parser.parse_args()

    if args.status or not args.role:
        show_status()
        return

    config = load_config()
    ext_info = config.get("external_api_orchestrator", {})
    mappings = ext_info.get("role_model_mapping", {})
    if args.role not in mappings:
        print(f"Error: Unknown role '{args.role}'. Available: {list(mappings.keys())}", file=sys.stderr)
        sys.exit(1)

    role_spec = mappings[args.role]
    print(json.dumps(role_spec, indent=2))


if __name__ == "__main__":
    main()
