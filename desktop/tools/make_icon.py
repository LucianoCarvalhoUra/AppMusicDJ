"""Gera assets/app.ico a partir do mesmo desenho usado na bandeja."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from djcrate.icon import draw_icon  # noqa: E402

out = ROOT / "assets" / "app.ico"
out.parent.mkdir(parents=True, exist_ok=True)
base = draw_icon(256)
base.save(out, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"Ícone gerado: {out}")
