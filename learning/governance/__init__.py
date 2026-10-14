"""Governance subpackage - Quản trị mô hình, chính sách & cohort nghiên cứu."""

import importlib

__all__ = [
    "PolicyGovernance",
    "encode",
    "freeze_cohort",
    "load_cohort",
    "GovernanceKernel",
    "ModelRegistry",
]

_EXPORTS = {
    "PolicyGovernance": (".policy_governance", "PolicyGovernance"),
    "encode": (".policy_registry", "encode"),
    "freeze_cohort": (".research_cohort", "freeze_cohort"),
    "load_cohort": (".research_cohort", "load_cohort"),
    "GovernanceKernel": (".governance_kernel", "GovernanceKernel"),
    "ModelRegistry": (".model_bundles", "ModelRegistry"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        mod_path, attr = _EXPORTS[name]
        mod = importlib.import_module(mod_path, package=__name__)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
