"""Lê plantas digitalizadas: encontra as áreas fechadas na imagem e os textos por OCR (Tesseract)."""
import math
import os
import re
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from shapely import affinity
from shapely.geometry import Polygon

LADO = 5000  # pixels no lado maior
CORTES = {"Todos os traços": .84, "Sem os traços muito claros": .76, "Traços médios e escuros": .68, "Traços escuros": .58, "Só os mais escuros": .46}
# nome: (corte de tinta, falha fechada em pixels, só traço sem cor)
VARIANTES = {n + sufixo: (c, f, cor) for n, c in [*CORTES.items(), ("Traços pretos e cinza", .84)]
             for sufixo, f, cor in [("", 0, n.startswith("Traços pretos")), (", fechando falhas", 7, n.startswith("Traços pretos"))]}


def desenhar_pagina(caminho, pagina, lado=LADO):
    """Página em RGB e quantos pixels cabem em um ponto do PDF."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(caminho))
    try:
        pg = pdf[pagina - 1]
        k = min(lado / max(pg.get_size()), 12)
        return np.array(pg.render(scale=k).to_pil().convert("RGB")), k
    finally:
        pdf.close()


def _preparar(rgb):
    """Tira sombras de foto e devolve luz relativa ao papel (0 a 1) e saturação."""
    rgb = cv2.GaussianBlur(rgb, (0, 0), .5)  # o grão da digitalização atrapalha divisa fina e número pequeno
    cinza = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    peq = cv2.resize(cinza, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA)
    papel = cv2.medianBlur(cv2.morphologyEx(peq, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)), 21)
    papel = cv2.resize(papel, cinza.shape[::-1], interpolation=cv2.INTER_LINEAR)
    luz = np.clip(cinza.astype(np.float32) / np.maximum(papel, 40), 0, 1)
    faixa = rgb.max(2).astype(np.int16) - rgb.min(2)
    return luz, faixa


def _separar(tinta):
    """Separa letras (manchas pequenas) de linhas do desenho."""
    n, rot, st, _ = cv2.connectedComponentsWithStats(tinta, connectivity=8)
    maior = np.maximum(st[:, 2], st[:, 3])
    letra = (maior < max(tinta.shape) * .022) & (st[:, 4] > 5)
    letra[0] = False
    linha = ~letra & (maior >= max(tinta.shape) * .022)
    linha[0] = False
    return letra[rot].astype(np.uint8), linha[rot].astype(np.uint8)


NUMERO = re.compile(r"\d+[.,]\d")


def _tesseract(img, psm, numeros=False):
    ok, png = cv2.imencode(".png", img)
    cmd = ["tesseract", "stdin", "stdout", "-l", "por", "--psm", str(psm), "--dpi", "300"]
    if numeros:
        cmd += ["-c", "tessedit_char_whitelist=" + (numeros if isinstance(numeros, str) else "0123456789.,m²ABCDEFLOTQ ")]
    try:
        r = subprocess.run([*cmd, "tsv"], input=png.tobytes(), capture_output=True, timeout=120,
                           env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return []
    grupos, anterior = [], None
    for lin in r.stdout.decode("utf-8", "replace").splitlines()[1:]:
        c = lin.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        x, y, w, h, conf = *map(int, c[6:10]), float(c[10])
        chave = tuple(c[2:5])
        unidade = re.fullmatch(r"[mMn]\W?[2²]?\W?", c[11].strip()) is not None
        g = grupos[-1] if grupos else None
        nova = NUMERO.match(c[11]) and g and NUMERO.search(g["t"])  # duas medidas lado a lado não são um texto só
        if g and chave == anterior and not nova and 0 <= x - g["x1"] < 1.3 * max(h, g["h"]):
            g["t"] += " " + c[11].strip()
            g.update(x1=x + w, y0=min(g["y0"], y), y1=max(g["y1"], y + h), h=max(h, g["h"]),
                     conf=g["conf"] if unidade else min(g["conf"], conf))  # o ² quase sempre sai com nota baixa
        else:
            grupos.append(dict(t=c[11].strip(), x0=x, y0=y, x1=x + w, y1=y + h, h=h, conf=conf))
        anterior = chave
    return grupos


def _texto(g, m, ang):
    """Leva o centro do texto da imagem girada para a página. m é a matriz afim página -> recorte."""
    inv = cv2.invertAffineTransform(m)
    x, y = inv @ np.array([(g["x0"] + g["x1"]) / 2, (g["y0"] + g["y1"]) / 2, 1])
    esc = math.hypot(inv[0, 0], inv[1, 0])
    return dict(t=g["t"], x=float(x), y=float(y), ang=ang, size=g["h"] * esc * 1.3, conf=g["conf"],
                larg=(g["x1"] - g["x0"]) * esc)


def _matriz(cx, cy, ang, esc, larg, alt):
    """Gira o desenho de forma que um texto com ângulo ang fique na horizontal, no centro do recorte."""
    a = math.radians(-ang)
    c, s = math.cos(a) * esc, math.sin(a) * esc
    return np.array([[c, -s, larg / 2 - c * cx + s * cy], [s, c, alt / 2 - s * cx - c * cy]], np.float64)


def _sobre(t, b):
    """O centro de t cai em cima do texto b?"""
    a = math.radians(b["ang"])
    dx, dy = t["x"] - b["x"], t["y"] - b["y"]
    return (abs(dx * math.cos(a) + dy * math.sin(a)) < b["larg"] * .55 + b["size"] * .1
            and abs(-dx * math.sin(a) + dy * math.cos(a)) < b["size"] * .55)


def _sem_repetir(textos):
    """Quando a mesma mancha foi lida em mais de um sentido, fica a leitura mais segura e completa."""
    bons = []
    for t in sorted(textos, key=lambda t: -(t["conf"] + min(len(t["t"]), 8) * 6)):
        if not any(_sobre(t, b) or _sobre(b, t) for b in bons):
            bons.append(t)
    return bons


def tamanho_nativo(caminho, pagina):
    """Pixels do lado maior quando a página é feita de imagens; None quando não é."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(caminho))
    try:
        pg = pdf[pagina - 1]
        maior = 0
        for i, o in enumerate(pg.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE], max_depth=3)):
            if i > 200:
                break
            (x0, _, x1, _), (w, _) = o.get_pos() if hasattr(o, "get_pos") else o.get_bounds(), o.get_px_size()
            if x1 - x0 > 20:
                maior = max(maior, w / (x1 - x0))
        return maior * max(pg.get_size()) or None
    except Exception:
        return None
    finally:
        pdf.close()


def ler_textos(rgb):
    luz, _ = _preparar(rgb)
    letras, _ = _separar((luz < .72).astype(np.uint8))
    perto = cv2.dilate(letras, np.ones((5, 5), np.uint8))
    limpa = np.where(perto > 0, (luz * 255).astype(np.uint8), 255).astype(np.uint8)
    h, w = limpa.shape

    def passe(ang):
        lw, lh = (w, h) if ang == 0 else (h, w)
        m = _matriz(w / 2, h / 2, ang, 1, lw, lh)
        img = cv2.warpAffine(limpa, m, (lw, lh), flags=cv2.INTER_LINEAR, borderValue=255)
        return [_texto(g, m, ang) for g in _tesseract(img, 11) if g["conf"] > 35]

    # apaga só os traços compridos e emenda as letras que eles cortavam: aparece o nome escrito sobre a divisa
    tinta, n = (luz < .8).astype(np.uint8), int(max(h, w) * .015)
    deitado = cv2.dilate(cv2.morphologyEx(tinta, cv2.MORPH_OPEN, np.ones((1, n), np.uint8)), np.ones((5, 3), np.uint8))
    em_pe = cv2.dilate(cv2.morphologyEx(tinta, cv2.MORPH_OPEN, np.ones((n, 1), np.uint8)), np.ones((3, 5), np.uint8))
    resto = tinta & ~(deitado | em_pe) & 1
    emenda = (cv2.morphologyEx(resto, cv2.MORPH_CLOSE, np.ones((15, 1), np.uint8)) & deitado) | \
             (cv2.morphologyEx(resto, cv2.MORPH_CLOSE, np.ones((1, 15), np.uint8)) & em_pe)
    inteira = np.where(resto > 0, luz * 255, np.where(emenda > 0, 60, 255)).astype(np.uint8)

    def geral(_):
        m = _matriz(w / 2, h / 2, 0, 1, w, h)
        return [dict(_texto(g, m, 0), conf=g["conf"] - 5) for g in _tesseract(inteira, 12)
                if g["conf"] > 30 and re.search(r"[^\W\d_]{3}", g["t"])]

    with ThreadPoolExecutor(2) as ex:
        tarefas = [ex.submit(passe, a) for a in (0, -90, 90)] + [ex.submit(geral, 0)]
        todos = [t for f in tarefas for t in f.result()]
    return _sem_repetir(todos), limpa


def ler_dentro(limpa, polis):
    """Segunda leitura, área por área e já endireitada: acerta mais em número pequeno e lote inclinado."""
    H, W = limpa.shape

    def um(p):
        ret = p.minimum_rotated_rectangle
        if ret.geom_type != "Polygon":
            return []
        (ax, ay), (bx, by), (cx_, cy_) = list(ret.exterior.coords)[:3]
        ang = math.degrees(math.atan2(by - ay, bx - ax))
        ang = (ang + 45) % 90 - 45
        d1, d2 = math.hypot(bx - ax, by - ay), math.hypot(cx_ - bx, cy_ - by)
        x0, y0, x1, y1 = (int(v) for v in p.bounds)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1 + 1, W), min(y1 + 1, H)
        rec = limpa[y0:y1, x0:x1].copy()
        masc = np.zeros(rec.shape, np.uint8)
        cv2.fillPoly(masc, [np.int32(np.array(p.exterior.coords) - (x0, y0))], 1)
        rec[masc == 0] = 255
        if (rec < 180).sum() < 12:
            return []
        esc = min(max(1000 / max(d1, d2), 1), 3)
        lado = int(math.hypot(d1, d2) * esc) + 40
        saida = []
        for giro in (0, -90):
            m = _matriz((x1 - x0) / 2, (y1 - y0) / 2, ang + giro, esc, lado, lado)
            img = cv2.warpAffine(rec, m, (lado, lado), flags=cv2.INTER_CUBIC, borderValue=255)
            for g in _tesseract(img, 11, True):
                if g["conf"] > 40:
                    t = _texto(g, m, ang + giro)
                    t["x"] += x0
                    t["y"] += y0
                    saida.append(t)
        return _sem_repetir(saida)

    with ThreadPoolExecutor(max(2, min(os.cpu_count() or 2, 8))) as ex:
        return [t for ts in ex.map(um, polis) for t in ts]


def regioes(rgb, variante):
    """Cada área branca cercada por traço vira um polígono, em pixels."""
    corte, falha, sem_cor = VARIANTES[variante]
    luz, faixa = _preparar(rgb)
    tinta = luz < corte
    if sem_cor:
        tinta &= faixa < 14 + 60 * (1 - luz)  # traço claro tem pouca cor mesmo quando é colorido
    _, linhas = _separar(tinta.astype(np.uint8))
    if falha:
        linhas = cv2.morphologyEx(linhas, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (falha, falha)))
    return areas_fechadas(linhas)


def areas_fechadas(linhas):
    """Cada área branca cercada por traço vira um polígono, em pixels."""
    linhas = cv2.dilate(linhas, np.ones((2, 2), np.uint8))
    dist, rot = cv2.distanceTransformWithLabels(linhas, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_CCOMP)
    n = int(rot.max()) + 1
    livre = np.bincount(rot[linhas == 0], minlength=n)
    total = rot.size
    rot[dist > 9] = 0  # traço grosso ou hachura cheia não pertence a ninguém
    objetos = [i for i in range(1, n) if total * 2.5e-5 < livre[i] < total * .7]
    if len(objetos) > 4000:
        objetos = sorted(objetos, key=lambda i: -livre[i])[:4000]
    # caixa de cada área, com folga para a parte do traço que ela absorveu
    nc, cc, st, _ = cv2.connectedComponentsWithStats((linhas == 0).astype(np.uint8), connectivity=8)
    par = np.zeros(n, np.int64)
    par[rot[linhas == 0]] = cc[linhas == 0]
    del cc, dist
    H, W = rot.shape
    lim = {i: (max(st[par[i], 0] - 10, 0), max(st[par[i], 1] - 10, 0), min(st[par[i], 0] + st[par[i], 2] + 10, W) - 1,
               min(st[par[i], 1] + st[par[i], 3] + 10, H) - 1) for i in objetos}
    polis = []
    for i in objetos:
        x0, y0, x1, y1 = lim[i]
        masc = (rot[y0:y1 + 1, x0:x1 + 1] == i).astype(np.uint8)
        masc = cv2.morphologyEx(np.pad(masc, 4), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        cont, hier = cv2.findContours(masc, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        if not cont:
            continue
        fora = max((c for c in range(len(cont)) if hier[0][c][3] < 0), key=lambda c: cv2.contourArea(cont[c]))

        def pontos(c):
            return cv2.approxPolyDP(cont[c], 2.6, True)[:, 0, :] + (x0 - 4, y0 - 4)
        ext = pontos(fora)
        if len(ext) < 3:
            continue
        furos = [pontos(c) for c in range(len(cont)) if hier[0][c][3] == fora and cv2.contourArea(cont[c]) > total * 1.5e-4]
        p = Polygon(ext, [f for f in furos if len(f) > 2])
        p = p if p.is_valid else p.buffer(0)
        if p.geom_type == "MultiPolygon":
            p = max(p.geoms, key=lambda g: g.area)
        if not p.is_empty:
            polis.append(p)
    return polis


def do_tamanho_de_lote(polis, textos):
    """Áreas que parecem lotes: tamanho próximo ao das áreas que já têm número ou metragem dentro."""
    from .analise import _dentro
    com = [polis[f].area for f, ts in _dentro(polis, [t for t in textos if t["tipo"] in ("lote", "area")]).items()]
    pagina = max((p.bounds[2] for p in polis), default=0) * max((p.bounds[3] for p in polis), default=0)
    com = [a for a in com if a < pagina * .06]
    if len(com) < 3:
        com = [p.area for p in polis if pagina * 1e-4 < p.area < pagina * .03] or com
    if not com:
        return []
    med = statistics.median(com)
    return [p for p in polis if med * .2 < p.area < med * 6][:500]


def para_pagina(p, k):
    return affinity.scale(p, 1 / k, 1 / k, origin=(0, 0))
