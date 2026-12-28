"""CAD2Sim test package."""

from pathlib import Path
import sys

_venv_sp = Path(__file__).resolve().parents[1] / ".venv" / "Lib" / "site-packages"
if _venv_sp.is_dir() and str(_venv_sp) not in sys.path:
    sys.path.append(str(_venv_sp))
