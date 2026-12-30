"""Gera uma planta fictícia de loteamento (PDF e DXF) no padrão de prancha de engenharia, para testes."""
import math
import sys
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

MM_POR_M = 1.0  # escala 1:1000


def br(v):
    return f"{v:.2f}".replace(".", ",")


def quadras():
    """(nome, origem em m, ângulo, colunas, largura, profundidade). Duas fileiras de lotes por quadra."""
    return [("A", (45, 175), 0, 9, 12, 30), ("B", (175, 175), 0, 9, 12, 30),
            ("C", (45, 95), 0, 9, 12, 30), ("D", (178, 92), 8, 8, 12.5, 28)]


def desenho():
    linhas, textos = [], []  # linhas: (camada, pontos em m); textos: (texto, x, y, ang, altura em m)
    for nome, (ox, oy), ang, n, l, p in quadras():
        a = math.radians(ang)

        def g(x, y):
            return ox + x * math.cos(a) - y * math.sin(a), oy + x * math.sin(a) + y * math.cos(a)
        linhas.append(("QUADRA", [g(0, 0), g(n * l, 0), g(n * l, 2 * p), g(0, 2 * p), g(0, 0)]))
        linhas.append(("DIVISA", [g(0, p), g(n * l, p)]))
        for i in range(1, n):
            linhas.append(("DIVISA", [g(i * l, 0), g(i * l, 2 * p)]))
        for i in range(n):
            for fila, num in ((1, i + 1), (0, 2 * n - i)):
                cy = p * (fila + .5)
                textos.append((f"{num:02d}", *g((i + .5) * l, cy + 2), ang, 3.2))
                textos.append((f"{br(l * p)} m²", *g((i + .5) * l, cy - 3), ang, 1.7))
                textos.append((br(l), *g((i + .5) * l, 2 * p - 1.8 if fila else 1.8), ang, 1.5))
                textos.append((br(p), *g(i * l + 1.4, cy + 7), ang + 90, 1.5))
        textos.append((f"QUADRA {nome}", *g(n * l / 2, p), ang, 3))
    linhas.append(("QUADRA", [(305, 90), (350, 95), (352, 235), (305, 235), (305, 90)]))
    textos += [("ÁREA VERDE", 328, 170, 0, 4), ("5.812,40 m²", 328, 163, 0, 2.5)]
    linhas.append(("QUADRA", [(45, 40), (150, 40), (150, 80), (45, 80), (45, 40)]))
    textos += [("ÁREA INSTITUCIONAL", 97, 62, 0, 4), ("4.200,00 m²", 97, 55, 0, 2.5)]
    textos += [("RUA DOS IPÊS", 160, 165, 0, 3), ("RUA DAS ARARAS", 164, 205, 90, 3), ("AVENIDA PANTANAL", 160, 242, 0, 3.5),
               ("RUA TUIUIÚ", 97, 87.5, 0, 3)]
    for k in range(9):  # curvas de nível cruzando os lotes
        linhas.append(("CURVAS", [(20 + 8 * i, 50 + 24 * k + 9 * math.sin(i / 5 + k)) for i in range(43)]))
    linhas.append(("FOLHA", [(10, 10), (410, 10), (410, 287), (10, 287), (10, 10)]))
    linhas.append(("FOLHA", [(290, 10), (290, 60), (410, 60)]))
    textos += [("PROJETO DE LOTEAMENTO - EXEMPLO FICTÍCIO", 350, 50, 0, 3), ("ESCALA 1:1000", 350, 35, 0, 3), ("FOLHA 01", 350, 22, 0, 3)]
    return linhas, textos


def pdf(caminho):
    linhas, textos = desenho()
    c = canvas.Canvas(str(caminho), pagesize=(420 * mm, 297 * mm))
    pena = {"QUADRA": ((0, 0, 0), .8), "DIVISA": ((0, 0, 0), .35), "CURVAS": ((.6, .4, .2), .15), "FOLHA": ((0, 0, 0), 1.2)}
    for cam, pts in linhas:
        cor, esp = pena[cam]
        c.setStrokeColorRGB(*cor)
        c.setLineWidth(esp)
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            c.line(x1 * mm, y1 * mm, x2 * mm, y2 * mm)
    for t, x, y, ang, alt in textos:
        c.saveState()
        c.translate(x * mm, y * mm)
        c.rotate(ang)
        c.setFont("Helvetica", alt * mm / .72)
        c.drawCentredString(0, -alt * mm / 2, t)
        c.restoreState()
    c.save()


def dxf(caminho):
    linhas, textos = desenho()
    doc = ezdxf.new("R2010", units=6)
    msp = doc.modelspace()
    for cam, pts in linhas:
        msp.add_lwpolyline(pts, dxfattribs={"layer": cam})
    for t, x, y, ang, alt in textos:
        msp.add_text(t, height=alt, rotation=ang).set_placement((x, y), align=TextEntityAlignment.MIDDLE_CENTER)
    doc.saveas(caminho)


if __name__ == "__main__":
    pasta = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    pdf(pasta / "loteamento-exemplo.pdf")
    dxf(pasta / "loteamento-exemplo.dxf")
