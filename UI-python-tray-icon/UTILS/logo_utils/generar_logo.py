#!/usr/bin/env python3
"""Genera el logo (cohete dentro de un circulo) como SVG/PNG en el color indicado.

Uso:
    python3 UTILS/logo-utils/generar_logo.py --color "#e74c3c"
    python3 UTILS/logo-utils/generar_logo.py --colores red "#00b894" --salida WEB/logos

Como modulo:
    from UTILS.logo_utils.generar_logo import generar_logo_svg, generar_logo_png
    img = generar_logo_png("#ffffff", 64)   # -> PIL.Image para tray/iconos
"""
import argparse
import io
import math
import os
import re

VIEWBOX = 256

# --- geometria (viewBox 256, eje de simetria x=128) ---

# Borde izquierdo de la nariz: dos curvas cubicas (el derecho es el espejo)
_MORRO_IZQ = (
    ((128, 8), (116, 20), (107, 37), (101, 54)),
    ((101, 54), (97, 64), (96, 74), (96, 84)),
)
CUERPO_XI, CUERPO_XD, CUERPO_YFIN = 96, 160, 160
VENTANA_CX, VENTANA_CY, VENTANA_R, VENTANA_RPUNTO = 128, 77, 17, 9
CIRCULO_CX, CIRCULO_CY, CIRCULO_R = 128, 154.5, 90.5

TOBERA = "M109 160 L147 160 L139 177 L117 177 Z"
ALA_IZQ = ("M98 109 C 91 115, 81 125, 73 136 C 69 142, 66 149, 65.5 158 "
           "C 65.5 168, 67 178, 70 188 C 73 195, 76 201, 80 205 L 85 204 "
           "C 84 196, 83.5 188, 85 182 C 88 174, 93 169, 100 165 "
           "C 102 163.5, 103.5 162, 104 161 L 104 140 Z")
ALA_DER = ("M158 109 C 165 115, 175 125, 183 136 C 187 142, 190 149, 190.5 158 "
           "C 190.5 168, 189 178, 186 188 C 183 195, 180 201, 176 205 L 171 204 "
           "C 172 196, 172.5 188, 171 182 C 168 174, 163 169, 156 165 "
           "C 154 163.5, 152.5 162, 152 161 L 152 140 Z")


def _pt_cubica(p0, p1, p2, p3, t):
    u = 1 - t
    return (u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
            u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1])


def _semiancho_morro(y):
    """Semiancho del morro a la altura `y` (muestrea sus cubicas)."""
    pts = []
    for p0, p1, p2, p3 in _MORRO_IZQ:
        pts.extend(_pt_cubica(p0, p1, p2, p3, i / 40) for i in range(41))
    if y <= pts[0][1]:
        return 128 - pts[0][0]
    if y >= pts[-1][1]:
        return 128 - pts[-1][0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if y0 <= y <= y1:
            f = (y - y0) / (y1 - y0) if y1 > y0 else 0.0
            return 128 - (x0 + f * (x1 - x0))
    return 128 - pts[-1][0]


def _circulo_path(cx, cy, r):
    return (f"M {cx + r:.1f} {cy:.1f} "
            f"A {r:.1f} {r:.1f} 0 1 0 {cx - r:.1f} {cy:.1f} "
            f"A {r:.1f} {r:.1f} 0 1 0 {cx + r:.1f} {cy:.1f} Z")


def _d_cuerpo() -> str:
    """Cuerpo con la ventana como anillo hueco (fill-rule evenodd)."""
    d = ["M128 8"]
    for p0, p1, p2, p3 in _MORRO_IZQ:
        d.append(f"C {p1[0]} {p1[1]}, {p2[0]} {p2[1]}, {p3[0]} {p3[1]}")
    d += [f"L {CUERPO_XI} {CUERPO_YFIN}",
          f"L {CUERPO_XD} {CUERPO_YFIN}",
          f"L {CUERPO_XD} 84",
          "C 160 74, 159 64, 155 54",
          "C 149 37, 140 20, 128 8",
          "Z",
          _circulo_path(VENTANA_CX, VENTANA_CY, VENTANA_R),
          _circulo_path(VENTANA_CX, VENTANA_CY, VENTANA_RPUNTO)]
    return " ".join(d)


def _arco_circulo(cx, cy, r, stroke, margen) -> str:
    """Arco del circulo exterior con hueco donde el morro lo atraviesa."""
    r_in = r - stroke / 2
    semi = _semiancho_morro(cy - r_in) + margen
    theta = math.asin(max(-0.99, min(0.99, semi / r_in)))
    x1, y1 = cx + r * math.sin(theta), cy - r * math.cos(theta)
    x2, y2 = cx - r * math.sin(theta), cy - r * math.cos(theta)
    return f"M {x1:.1f} {y1:.1f} A {r:.1f} {r:.1f} 0 1 1 {x2:.1f} {y2:.1f}"


def _paths_cohete(fill: str) -> str:
    """Silueta del cohete: cuerpo con ventana, tobera y alas en garra."""
    return f"""
    <path fill="{fill}" fill-rule="evenodd" d="{_d_cuerpo()}"/>
    <path fill="{fill}" d="{TOBERA}"/>
    <path fill="{fill}" d="{ALA_IZQ}"/>
    <path fill="{fill}" d="{ALA_DER}"/>
"""


def generar_logo_svg(color: str, grosor_circulo: float = 8.0, margen_corte: float = 6) -> str:
    """Devuelve el SVG del logo (cohete en un circulo) como string."""
    arco = _arco_circulo(CIRCULO_CX, CIRCULO_CY, CIRCULO_R, grosor_circulo, margen_corte)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEWBOX} {VIEWBOX}" width="{VIEWBOX}" height="{VIEWBOX}">
  <!-- Circulo exterior (cortado donde el cohete lo atraviesa) -->
  <path fill="none" stroke="{color}" stroke-width="{grosor_circulo}" d="{arco}"/>
  <!-- Cohete con ventana -->
  {_paths_cohete(color)}
</svg>
"""


def generar_logo_png(color: str, size: int = 64):
    """Rasteriza el logo. cairosvg si esta instalado; si no, dibujo PIL
    directo del mismo path (Windows: cairosvg ademas exige libcairo)."""
    try:
        import cairosvg
        png = cairosvg.svg2png(
            bytestring=generar_logo_svg(color).encode("utf-8"),
            output_width=size, output_height=size)
        return Image.open(io.BytesIO(png)).convert("RGBA")
    except Exception:
        return _logo_pil(color, size)


def _muestra_path(d: str, n: int = 24) -> list:
    """Convierte un path SVG de comandos absolutos (M/L/C/Z) en puntos."""
    toks = re.findall(r"[MLCZ]|[-\d.]+", d)
    pts, i, cur = [], 0, (0.0, 0.0)
    while i < len(toks):
        t = toks[i]
        if t in ("M", "L"):
            cur = (float(toks[i + 1]), float(toks[i + 2]))
            i += 3
            pts.append(cur)
        elif t == "C":
            v = [float(x) for x in toks[i + 1:i + 7]]
            i += 7
            p1, p2, p3 = (v[0], v[1]), (v[2], v[3]), (v[4], v[5])
            pts += [_pt_cubica(cur, p1, p2, p3, k / n)
                    for k in range(1, n + 1)]
            cur = p3
        else:  # Z o token inesperado
            i += 1
    return pts


def _logo_pil(color: str, size: int = 64, stroke: float = 8.0,
              margen_corte: float = 6):
    """Rasteriza el logo sin cairo: mismo path, poligonos y arco PIL."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (VIEWBOX, VIEWBOX), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)

    # cuerpo: borde izquierdo del morro muestreado + espejo a la derecha
    izq = []
    for p0, p1, p2, p3 in _MORRO_IZQ:
        izq += [_pt_cubica(p0, p1, p2, p3, k / 40) for k in range(1, 41)]
    cuerpo = ([(128, 8)] + izq
              + [(CUERPO_XI, CUERPO_YFIN), (CUERPO_XD, CUERPO_YFIN)]
              + [(256 - x, y) for x, y in reversed(izq)])
    dr.polygon(cuerpo, fill=color)

    # ventana como anillo: agujero exterior + punto interior del color
    cx, cy = VENTANA_CX, VENTANA_CY
    r = VENTANA_R
    dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(0, 0, 0, 0))
    r = VENTANA_RPUNTO
    dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)

    # tobera + alas
    for d in (TOBERA, ALA_IZQ, ALA_DER):
        dr.polygon(_muestra_path(d), fill=color)

    # arco exterior con el hueco donde el morro lo atraviesa
    r_in = CIRCULO_R - stroke / 2
    semi = _semiancho_morro(CIRCULO_CY - r_in) + margen_corte
    theta = math.degrees(math.asin(max(-0.99, min(0.99, semi / r_in))))
    bb = [CIRCULO_CX - CIRCULO_R, CIRCULO_CY - CIRCULO_R,
          CIRCULO_CX + CIRCULO_R, CIRCULO_CY + CIRCULO_R]
    dr.arc(bb, start=theta - 90, end=270 - theta, fill=color,
           width=max(1, round(stroke)))
    return img.resize((size, size), Image.LANCZOS)


def _nombre_archivo(color: str) -> str:
    """Convierte un color en un nombre de archivo seguro."""
    nombre = color.strip().lstrip("#")
    nombre = re.sub(r"[^A-Za-z0-9_-]+", "-", nombre).strip("-").lower()
    return f"logo-{nombre}.svg"


def generar_archivos(colores, salida: str) -> list:
    """Genera un SVG por cada color. Devuelve la lista de rutas creadas."""
    os.makedirs(salida, exist_ok=True)
    rutas = []
    for color in colores:
        ruta = os.path.join(salida, _nombre_archivo(color))
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(generar_logo_svg(color))
        rutas.append(ruta)
    return rutas


def main():
    parser = argparse.ArgumentParser(description="Genera el logo en SVG con el/los colores indicados.")
    parser.add_argument("--color", action="append", default=[],
                        help="Color del logo (nombre CSS o hex). Repetible.")
    parser.add_argument("--colores", nargs="+", default=[],
                        help="Varios colores de una vez.")
    parser.add_argument("--salida", default=os.path.dirname(os.path.abspath(__file__)),
                        help="Directorio donde guardar los SVG (default: la carpeta de este script).")
    args = parser.parse_args()

    colores = args.color + args.colores or ["#ffffff"]

    for ruta in generar_archivos(colores, args.salida):
        print(f"Generado: {ruta}")


if __name__ == "__main__":
    main()
