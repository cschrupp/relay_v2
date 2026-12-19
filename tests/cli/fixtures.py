"""CLI test support: the drift suite's throwaway git repository, shared by CLI tests."""

import importlib.util
from pathlib import Path

_DRIFT = Path(__file__).parent.parent / "drift" / "conftest.py"
_spec = importlib.util.spec_from_file_location("drift_conftest_impl", _DRIFT)
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"cannot load {_DRIFT}")
_drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_drift)

FixtureRepo = _drift.FixtureRepo
