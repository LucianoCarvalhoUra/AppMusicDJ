"""Ícone do aplicativo, desenhado por código (sem arquivos de imagem para manter)."""
from PIL import Image, ImageDraw


def draw_icon(size: int = 256) -> Image.Image:
    scale = 4  # desenha maior e reduz, para ficar suave
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.22), fill=(9, 9, 11, 255))
    margin = int(s * 0.14)
    d.ellipse((margin, margin, s - margin, s - margin), fill=(16, 185, 129, 255))
    ring = int(s * 0.30)
    d.ellipse((ring, ring, s - ring, s - ring), fill=(9, 9, 11, 255))
    dot = int(s * 0.44)
    d.ellipse((dot, dot, s - dot, s - dot), fill=(16, 185, 129, 255))

    return img.resize((size, size), Image.LANCZOS)
