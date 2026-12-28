"""Regenerate docs/TOOLS.md directly from ToolCatalog metadata."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
VENV_SP = ROOT / ".venv" / "Lib" / "site-packages"
if VENV_SP.is_dir() and str(VENV_SP) not in sys.path:
    sys.path.append(str(VENV_SP))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad2sim.runtime.tools import ToolCatalog


def main() -> None:
    md = ToolCatalog().generate_tools_markdown()
    out = ROOT / "docs" / "TOOLS.md"
    out.write_text(md, encoding="utf-8")
    print(f"Wrote {out} ({len(md)} bytes)")


if __name__ == "__main__":
    main()
