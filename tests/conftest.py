"""Make both the repo root and src/ importable for tests (zero install).

- repo root → `from src import main` (the org template's test style)
- src/      → `from dispatch import ...`, `from services.scoring import ...`
             (matches the deploy layout where src/ is the PYTHONPATH root)

CI uses `pythonpath = ["src"]` from pyproject; this conftest covers local runs.
"""
import sys
from pathlib import Path

_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_root))
sys.path.insert(0, str(_root / "src"))
