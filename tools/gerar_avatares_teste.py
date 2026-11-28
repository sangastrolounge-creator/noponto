"""Gera as 20 fotos fictícias (ilustrações) da empresa de testes em app/empresa_teste_fotos/.
Rodar da raiz: python tools/gerar_avatares_teste.py (precisa do Pillow; as imagens já vão no repositório)."""
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

PASTA = Path(__file__).resolve().parent.parent / "app" / "empresa_teste_fotos"
PELES = ["#f1c7a5", "#e0ac83", "#c68a5e", "#a86b45", "#8a5232", "#6b3d24", "#f5d3b8", "#d49a72"]
CABELOS = ["#2b1a12", "#3d2614", "#5a3a1e", "#1c1c1c", "#7b4a24", "#a0622d", "#d8b072", "#4a2f22"]
FUNDOS = ["#dbe4ff", "#ffe3d6", "#d9f2e6", "#f3e1ff", "#fff1c2", "#d6f0ff", "#ffd9e4", "#e6e9f0"]
ROUPAS = ["#4f6bf5", "#2e9e6b", "#e0703a", "#8a5cf6", "#d94a6a", "#2b8fbf", "#555c70", "#c99a1e"]
# 1 = cabelo longo, 0 = curto (segue a ordem da equipe em app/empresa_teste.py)
LONGO = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]


def avatar(i: int) -> Image.Image:
    r = random.Random(f"avatar-{i}")
    T, S = 320, 4                      # desenha grande e reduz (bordas suaves)
    W = T * S
    im = Image.new("RGB", (W, W), r.choice(FUNDOS))
    d = ImageDraw.Draw(im)
    pele, cabelo, roupa = r.choice(PELES), r.choice(CABELOS), r.choice(ROUPAS)
    cx = W // 2
    longo = LONGO[i]
    # cabelo atrás (longo)
    if longo:
        d.rounded_rectangle((cx - 300, 330, cx + 300, 1030), radius=260, fill=cabelo)
    # ombros e roupa
    d.ellipse((cx - 560, 930, cx + 560, 1900), fill=roupa)
    d.polygon([(cx - 110, 940), (cx + 110, 940), (cx, 1080)], fill=pele)
    # pescoço
    d.rounded_rectangle((cx - 95, 760, cx + 95, 990), radius=60, fill=pele)
    # rosto
    d.ellipse((cx - 250, 300, cx + 250, 900), fill=pele)
    # orelhas
    d.ellipse((cx - 285, 560, cx - 215, 690), fill=pele)
    d.ellipse((cx + 215, 560, cx + 285, 690), fill=pele)
    # cabelo da frente
    estilo = r.randint(0, 2)
    if longo:
        d.chord((cx - 270, 260, cx + 270, 760), 180, 360, fill=cabelo)
        if estilo == 0:
            d.pieslice((cx - 270, 260, cx + 150, 700), 180, 270, fill=cabelo)
    else:
        if estilo == 2:                # crespo/cacheado
            for k in range(9):
                a = 190 + k * 20
                import math
                x = cx + 230 * math.cos(math.radians(a))
                y = 520 + 230 * math.sin(math.radians(a))
                d.ellipse((x - 95, y - 95, x + 95, y + 95), fill=cabelo)
        else:
            d.chord((cx - 262, 270, cx + 262, 680), 180, 360, fill=cabelo)
            if estilo == 1:
                d.pieslice((cx - 262, 270, cx + 120, 640), 180, 250, fill=cabelo)
    # olhos, sobrancelhas, nariz e sorriso
    olho = "#2a2320"
    for s in (-1, 1):
        ox = cx + s * 95
        d.ellipse((ox - 24, 595, ox + 24, 645), fill=olho)
        d.ellipse((ox - 8, 604, ox + 4, 616), fill="#ffffff")
        d.line((ox - 45, 552, ox + 40, 545 if s < 0 else 552), fill=cabelo, width=16)
    d.line((cx, 650, cx - 14, 720, cx + 12, 728), fill="#00000030", width=10)
    d.arc((cx - 85, 690, cx + 85, 810), 20, 160, fill="#8c3b3b", width=16)
    # bochechas
    for s in (-1, 1):
        d.ellipse((cx + s * 165 - 40, 700, cx + s * 165 + 40, 750), fill="#f0a0a040")
    im = im.resize((T, T), Image.LANCZOS).filter(ImageFilter.SMOOTH)
    return im


def main():
    PASTA.mkdir(parents=True, exist_ok=True)
    for i in range(20):
        avatar(i).save(PASTA / f"{i + 1:02d}.png", optimize=True)
    print("fotos:", len(list(PASTA.glob("*.png"))))


if __name__ == "__main__":
    main()
