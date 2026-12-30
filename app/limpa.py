"""Leitura de imagem limpa exportada do CAD (sem grão de scanner).

As cores separam divisas, curvas de nível e números, e cada texto é lido no ângulo em que foi escrito.
"""
import math
import os
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from .imagem import _matriz, _sem_repetir, _tesseract, _texto, areas_fechadas

VARIANTES = {  # nome: camadas que contam como divisa
    "Linhas pretas": ("preto",),
    "Linhas pretas e amarelas": ("preto", "amarelo"),
    "Todas, menos vermelhas e marrons": ("preto", "amarelo", "verde", "azul"),
    "Linhas azuis e pretas": ("azul", "preto"),
    "Linhas azuis e vermelhas": ("azul", "vermelho"),
    "Linhas verdes, amarelas e azuis": ("verde", "amarelo", "azul"),
    "Todas as linhas": ("preto", "amarelo", "verde", "azul", "vermelho"),
}


def eh_limpa(rgb):
    """Papel quase todo branco puro: veio de computador, não de scanner."""
    am = rgb[::7, ::7].reshape(-1, 3)
    return (am.min(1) >= 250).mean() > .6


def camadas(rgb):
    alto, baixo = rgb.max(2).astype(np.int16), rgb.min(2).astype(np.int16)
    faixa = alto - baixo
    tinta = baixo < 205
    # misturar uma cor com o branco do papel não muda esta razão: a borda suave do traço continua na camada certa
    pureza = faixa / np.maximum(255 - baixo, 1)
    matiz = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 0]
    cor = tinta & (pureza > .3)
    preto = tinta & ~cor
    m = {"preto": preto, "vermelho": cor & ((matiz < 18) | (matiz > 160)), "amarelo": cor & (matiz >= 18) & (matiz < 38),
         "verde": cor & (matiz >= 38) & (matiz < 90), "azul": cor & (matiz >= 90) & (matiz <= 160)}
    # foto aérea colada na prancha não é desenho
    cheio = cv2.boxFilter(tinta.astype(np.float32), -1, (61, 61)) > .85
    foto = cv2.dilate(cheio.astype(np.uint8), np.ones((75, 75), np.uint8)) > 0
    return {n: (v & ~foto).astype(np.uint8) for n, v in m.items()}


def separar(mascara, escala):
    """Letras são manchas pequenas; o resto é linha."""
    n, rot, st, _ = cv2.connectedComponentsWithStats(mascara, connectivity=8)
    maior = np.maximum(st[:, 2], st[:, 3])
    letra = (maior < 42 * escala) & (st[:, 4] > 6)
    linha = (maior >= 42 * escala)
    letra[0] = linha[0] = False
    return letra[rot].astype(np.uint8), linha[rot].astype(np.uint8)


def tracos(cam, variante, escala):
    """Fica só com o que é reto por um bom trecho, em qualquer direção. Letra encostada na divisa some aqui."""
    alto = round(26 * escala) | 1  # em meia resolução
    nucleos = []
    for i in range(30):
        a = math.pi * i / 30
        dx, dy = math.cos(a) * alto / 2, math.sin(a) * alto / 2
        n = np.zeros((alto, alto), np.uint8)
        cv2.line(n, (round(alto // 2 - dx), round(alto // 2 - dy)), (round(alto // 2 + dx), round(alto // 2 + dy)), 1, 1)
        ys, xs = np.nonzero(n)
        nucleos.append(n[ys.min():ys.max() + 1, xs.min():xs.max() + 1])
    m = np.zeros_like(cam["preto"])
    for n in VARIANTES[variante]:
        m |= cam[n]
    h, w = m.shape
    _, meia = separar(cv2.dilate(m, np.ones((3, 3), np.uint8))[::2, ::2].copy(), escala / 2)
    junto = np.zeros_like(meia)
    with ThreadPoolExecutor(max(2, min(os.cpu_count() or 2, 4))) as ex:
        for p in ex.map(lambda n: cv2.morphologyEx(meia, cv2.MORPH_OPEN, n), nucleos):
            junto |= p
    return cv2.resize(junto, (w, h), interpolation=cv2.INTER_NEAREST)


def regioes(retos, escala, falha=5):
    linhas = cv2.morphologyEx(retos, cv2.MORPH_CLOSE, np.ones((falha, falha), np.uint8))
    return [q for q in (retificar(p, escala) for p in areas_fechadas(linhas)) if q.geom_type == "Polygon" and not q.is_empty]


def retificar(p, escala):
    """Ajusta cada lado a uma reta e refaz os cantos no encontro das retas, como no desenho original."""
    from shapely.geometry import Polygon
    base = p.simplify(4.5 * escala)
    if base.geom_type != "Polygon" or len(base.exterior.coords) > 400:
        return p.simplify(2 * escala)
    anel = p.exterior
    passos = max(int(anel.length / (3 * escala)), 8)
    am = np.array([anel.interpolate(i / passos, normalized=True).coords[0] for i in range(passos)])
    c = np.array(base.exterior.coords[:-1])
    n = len(c)
    # canto comido pela espessura do traço: um lado curtíssimo entre dois longos some
    fica = [i for i in range(n) if not (np.hypot(*(c[(i + 1) % n] - c[i])) < 14 * escala
                                        and np.hypot(*(c[i] - c[i - 1])) > 45 * escala and np.hypot(*(c[(i + 2) % n] - c[(i + 1) % n])) > 45 * escala)]
    c = c[fica] if len(fica) >= 3 else c
    n = len(c)
    retas = []
    for i in range(n):
        a, b = c[i], c[(i + 1) % n]
        comp = np.hypot(*(b - a))
        d = (b - a) / max(comp, 1e-6)
        r = (a, d)
        if comp > 30 * escala:
            t, h = (am - a) @ d, np.abs((am - a) @ np.array([-d[1], d[0]]))
            meio = am[(t > comp * .14) & (t < comp * .86) & (h < 9 * escala)]
            if len(meio) > 5:
                m = np.median(meio, 0) if len(meio) < 8 else meio.mean(0)
                for _ in range(2):  # a segunda volta ignora os pontos deslocados por letra ou cruzamento
                    _, _, vt = np.linalg.svd(meio - m, full_matrices=False)
                    e = vt[0] if vt[0] @ d > 0 else -vt[0]
                    f = np.abs((meio - m) @ np.array([-e[1], e[0]]))
                    bons = meio[f <= max(np.median(f) * 2.2, .6)]
                    if len(bons) < 5:
                        break
                    meio, m = bons, bons.mean(0)
                if e @ d > .97:
                    r = (m, e)
        retas.append(r)
    novos = []
    for i in range(n):
        (a, d), (b, e) = retas[i - 1], retas[i]
        cruz = d[0] * e[1] - d[1] * e[0]
        v = c[i]
        if abs(cruz) > .1:
            q = a + d * (((b - a)[0] * e[1] - (b - a)[1] * e[0]) / cruz)
            if np.hypot(*(q - v)) < 26 * escala:
                v = q
        else:
            v = ((a + d * ((v - a) @ d)) + (b + e * ((v - b) @ e))) / 2
        novos.append(v)
    q = Polygon(novos, [r.simplify(2 * escala) for r in p.interiors])
    return q if q.is_valid and abs(q.area / max(p.area, 1) - 1) < .12 else p.simplify(2 * escala)


def _imagem(mascara):
    return np.where(mascara > 0, 0, 255).astype(np.uint8)


def _cinza(rgb, mascara):
    """Só os pixels da camada e a borda suave deles, com o resto em branco."""
    perto = cv2.dilate(mascara, np.ones((3, 3), np.uint8)) > 0
    return np.where(perto, cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 255).astype(np.uint8)


def textos_deitados(rgb, cam):
    """Leitura comum, na horizontal: metragem, títulos e nomes de áreas."""
    letras, _ = separar(cam["preto"], max(rgb.shape) / 7000)
    img = _cinza(rgb, letras)
    h, w = img.shape
    m = _matriz(w / 2, h / 2, 0, 1, w, h)
    return [_texto(g, m, 0) for g in _tesseract(img, 11) if g["conf"] > 30]


def _ler_recorte(img, cx, cy, ang, larg, alt, psm, letras="0123456789.,m²", altura=46):
    esc = min(max(altura / alt, 1), 6)
    W, H = int(larg * esc) + 50, int(alt * esc * 1.5) + 40
    m = _matriz(cx, cy, ang, esc, W, H)
    rec = cv2.warpAffine(img, m, (W, H), flags=cv2.INTER_CUBIC, borderValue=255)
    return [_texto(g, m, ang) for g in _tesseract(rec, psm, letras)]


def _de_pe(ang):
    """Em desenho técnico o texto nunca fica de cabeça para baixo."""
    ang = (ang + 90) % 180 - 90
    return ang if ang > -89 else 90 + (ang + 90)


def _metades(img):
    """Recorta os dois algarismos de um número já endireitado, no mesmo tamanho."""
    b = img > 90
    xs, ys = np.nonzero(b.any(0))[0], np.nonzero(b.any(1))[0]
    if len(xs) < 12 or len(ys) < 12:
        return None
    x0, x1, y0, y1 = xs[0], xs[-1] + 1, ys[0], ys[-1] + 1
    if not .8 < (x1 - x0) / (y1 - y0) < 2.4:
        return None
    # corta onde há menos tinta perto do meio
    col = img[y0:y1, x0:x1].astype(np.float32).sum(0)
    w = x1 - x0
    meio = x0 + int(w * .36) + int(np.argmin(col[int(w * .36):max(int(w * .64), int(w * .36) + 1)]))
    saida = []
    for a, c in ((x0, meio), (meio, x1)):
        p = img[y0:y1, a:c]
        col = np.nonzero((p > 90).any(0))[0]
        if len(col) < 2:
            return None
        p = p[:, col[0]:col[-1] + 1].astype(np.float32)
        lado = np.zeros((p.shape[0], max(int(p.shape[0] * .75), p.shape[1])), np.float32)
        ini = (lado.shape[1] - p.shape[1]) // 2
        lado[:, ini:ini + p.shape[1]] = p
        q = cv2.GaussianBlur(cv2.resize(lado, (18, 26), interpolation=cv2.INTER_AREA), (0, 0), 1)
        q -= q.mean()
        saida.append(q / (np.linalg.norm(q) + 1e-6))
    return saida


def _comparar_algarismos(lidos):
    """Usa os números lidos com segurança como modelo da letra do projeto para reler os duvidosos."""
    modelos = {}
    for t in lidos:
        if t["conf"] > 88 and len(t["t"]) == 2:
            img = next((g for a, g in t["giros"] if a == t["base"]), None)
            m = _metades(img) if img is not None else None
            for d, q in zip(t["t"], m or []):
                modelos.setdefault(d, []).append(q)
    if len(modelos) < 9:
        return
    for t in lidos:
        placar = {}
        for _, img in t["giros"]:
            m = _metades(img)
            if not m:
                continue
            notas = [{d: float(np.mean(sorted((float((q * r).sum()) for r in ms if r is not q), reverse=True)[:3] or [0])) for d, ms in modelos.items()} for q in m]
            for a, na in notas[0].items():
                for b, nb in notas[1].items():
                    placar[a + b] = max(placar.get(a + b, 0), (na + nb) / 2)
        if not placar:
            continue
        ordem = sorted(placar, key=placar.get, reverse=True)
        melhor, folga = ordem[0], placar[ordem[0]] - placar[ordem[1]]
        if melhor == t["t"]:
            t["conf"] = max(t["conf"], 90)
        elif t["conf"] < 88 and placar[melhor] > .72:
            t["votos"][melhor] = t["votos"].get(melhor, 0) + 400 * placar[melhor]
            t.update(t=melhor, conf=85 if folga > .03 else 65)
        elif placar[melhor] > .85 and folga > .05:
            t["conf"] = min(t["conf"], 65)
        for n in ordem[:4]:
            t["votos"].setdefault(n, placar[n] * 50)


def numeros_em_circulo(rgb, cam, escala):
    """Número de lote dentro de círculo, em qualquer cor e giro."""
    cinza_total = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    achados, cinza = [], {}
    for nome in ("azul", "preto", "verde", "vermelho"):
        for m in (cam[nome], cv2.morphologyEx(cam[nome], cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))):  # anel cortado por outra linha
            cont, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
            for c, h in zip(cont, hier[0] if hier is not None else []):
                if h[3] < 0:  # interessa o lado de dentro do anel
                    continue
                (x, y), r = cv2.minEnclosingCircle(c)
                if 9 * escala < r < 60 * escala and cv2.contourArea(c) > math.pi * r * r * .6 \
                        and not any(n == nome and math.hypot(x - a, y - b) < r for n, a, b, _ in achados):
                    achados.append((nome, x, y, r))
    for nome in {a[0] for a in achados}:
        cinza[nome] = np.where(cv2.dilate(cam[nome], np.ones((3, 3), np.uint8)) > 0, cinza_total, 255).astype(np.uint8)

    def um(item):
        nome, x, y, r = item
        L = int(r) + 4
        xi, yi = int(round(x)), int(round(y))
        if min(xi, yi) < L or yi + L >= rgb.shape[0] or xi + L >= rgb.shape[1]:
            return None
        corte = np.s_[yi - L:yi + L + 1, xi - L:xi + L + 1]
        img, masc = cinza[nome][corte].copy(), cam[nome][corte].copy()
        gy, gx = np.mgrid[-L:L + 1, -L:L + 1]
        masc[np.hypot(gx, gy) > r * .86] = 0
        n, rot, st, ce = cv2.connectedComponentsWithStats(masc, connectivity=8)
        digs = [i for i in range(1, n) if st[i, 4] > r * .8 and np.hypot(*(ce[i] - L)) < r * .72]
        if not digs:
            return None
        masc = np.isin(rot, digs).astype(np.uint8)
        img[cv2.dilate(masc, np.ones((3, 3), np.uint8)) == 0] = 255
        ys, xs = np.nonzero(masc)
        if len(digs) in (2, 3):
            d = max((ce[b] - ce[a] for i, a in enumerate(digs) for b in digs[i + 1:]), key=lambda v: np.hypot(*v))
            angs = [math.degrees(math.atan2(d[1], d[0]))]
        else:  # algarismos encostados: o lado mais comprido da mancha dá a direção
            _, _, vt = np.linalg.svd(np.column_stack([xs - xs.mean(), ys - ys.mean()]), full_matrices=False)
            p = math.degrees(math.atan2(vt[0][1], vt[0][0]))
            angs = [p, p - 20, p + 20]
        angs = [_de_pe(v) for v in angs]
        if abs(abs(angs[0]) - 90) < 14:  # quase na vertical, pode estar escrito para qualquer um dos lados
            angs.append(angs[0] + 180)
        votos = {}
        for ang in angs:
            for alt, grosso in ((48, 1), (36, 1), (48, 0), (32, 0)):
                esc = alt / r
                lw, lh = int(r * 2 * esc) + 30, int(r * 2 * esc) + 10
                rec = cv2.warpAffine(img, _matriz(xs.mean(), ys.mean(), ang, esc, lw, lh), (lw, lh), flags=cv2.INTER_CUBIC, borderValue=255)
                if grosso:
                    rec = cv2.erode(rec, np.ones((3, 3), np.uint8))
                for g in _tesseract(rec, 7, "0123456789"):
                    d = g["t"].replace(" ", "")
                    if 0 < len(d) < 4 and d.isdigit():
                        votos[d] = votos.get(d, 0) + max(g["conf"], 1) * (1 if len(d) > 1 else .4)
        if not votos:
            votos = {"": 1}
        d = max(votos, key=votos.get)
        total = sum(votos.values())
        giros = []
        for ang in sorted({v + e for v in angs for e in (-8, -4, 0, 4, 8)}):
            m = _matriz(xs.mean(), ys.mean(), ang, 40 / r, 120, 90)
            giros.append((ang, 255 - cv2.warpAffine(img, m, (120, 90), flags=cv2.INTER_CUBIC, borderValue=255)))
        return dict(t=d, x=x, y=y, ang=0, size=r * .9, larg=r * 2, circulo=True, camada=nome, raio=r, votos=votos, giros=giros, base=angs[0],
                    conf=min(99, 100 * votos[d] / total) if d and total > 100 else 20 if d else 0)

    with ThreadPoolExecutor(max(2, min(os.cpu_count() or 2, 8))) as ex:
        lidos = [r for r in ex.map(um, achados) if r]
    # o símbolo de lote se repete igual: mesma cor e mesmo raio
    bons = [t for t in lidos if t["conf"] > 60 and len(t["t"]) > 1]
    if len(bons) < 4:
        return []
    ref = max(bons, key=lambda t: sum(abs(b["raio"] / t["raio"] - 1) < .12 and b["camada"] == t["camada"] for b in bons))
    iguais = [t for t in lidos if t["camada"] == ref["camada"] and abs(t["raio"] / ref["raio"] - 1) < .22]
    if len(iguais) < 4:
        return []
    # círculos que outra linha interrompeu: procura o mesmo anel, no mesmo tamanho
    raio = float(np.median([t["raio"] for t in iguais]))
    L = int(raio) + 4
    gy, gx = np.mgrid[-L:L + 1, -L:L + 1]
    anel = (np.abs(np.hypot(gx, gy) - raio) < 1.6).astype(np.float32)
    grosso = cv2.dilate(cam[ref["camada"]], np.ones((3, 3), np.uint8)).astype(np.float32)
    nota = cv2.filter2D(grosso, cv2.CV_32F, anel / anel.sum(), borderType=cv2.BORDER_CONSTANT)
    ys, xs = np.nonzero(nota > .72)
    novos = []
    for i in np.argsort(-nota[ys, xs])[:20000]:
        if all(math.hypot(xs[i] - a["x"], ys[i] - a["y"]) > raio for a in iguais) and all(math.hypot(xs[i] - b[1], ys[i] - b[2]) > raio for b in novos):
            novos.append((ref["camada"], float(xs[i]), float(ys[i]), raio))
            if len(novos) > 60:
                break
    iguais += [r for r in map(um, novos) if r and (r["conf"] > 40 or len(r["t"]) > 1)]
    _comparar_algarismos(iguais)
    dois = sum(len(t["t"]) == 2 for t in iguais) > len(iguais) * .8
    for t in iguais:
        if dois and len(t["t"]) == 1:  # todos têm dois algarismos: um só é leitura pela metade
            t.update(t="", conf=0)
    # número repetido em que uma das leituras alternativas ainda não foi usada
    for _ in range(3):
        usados = {}
        for t in iguais:
            usados.setdefault(t["t"], []).append(t)
        if sum(len(v) > 1 for k, v in usados.items() if k) > len(iguais) * .2:
            break  # numeração recomeça a cada quadra: repetir é normal
        for d, ts in usados.items():
            for t in sorted(ts, key=lambda t: -t["votos"].get(d, 0))[1:] if d else []:
                outras = [o for o in t["votos"] if o not in usados and len(o) == len(d)]
                if outras:
                    t["t"] = max(outras, key=t["votos"].get)
                    t["conf"] = 50
    return [{c: v for c, v in t.items() if c not in ("votos", "giros", "base")} for t in iguais]


def cotas_desenhadas(rgb, cam, retos, polis, escala):
    """Copia o próprio desenho das cotas escritas junto às divisas: fica idêntico ao projeto, sem risco de leitura errada."""
    from shapely import STRtree
    from shapely.geometry import Point
    # letra solta fica intacta; só a que encosta na divisa é separada dela e emendada
    _, rot0, st0, ce0 = cv2.connectedComponentsWithStats(cam["preto"], connectivity=8)
    solta = np.maximum(st0[:, 2], st0[:, 3]) < 32 * escala
    solta[0] = False
    soltas = solta[rot0]
    divisa = np.zeros_like(cam["preto"])
    for p in polis:
        cv2.polylines(divisa, [np.int32(np.round(p.exterior.coords))], True, 1, max(3, round(4 * escala)))
    presas = np.where(soltas, 0, cam["preto"]).astype(np.uint8)
    # a divisa de verdade, mesmo onde o contorno calculado desvia um pouco
    presas &= ~(divisa | (cv2.dilate(retos, np.ones((2, 2), np.uint8)) & cv2.dilate(divisa, np.ones((7, 7), np.uint8)))) & 1
    perto = cv2.dilate(divisa, np.ones((5, 5), np.uint8))
    presas |= cv2.morphologyEx(presas, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) & perto
    base = (soltas | (presas > 0)).astype(np.uint8)
    cinza = 255 - cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    n, rot, st, ce = cv2.connectedComponentsWithStats(base, connectivity=8)
    tam = np.maximum(st[:, 2], st[:, 3])
    zona = STRtree([p.exterior.buffer(26 * escala) for p in polis])
    ids = [i for i in range(1, n) if tam[i] < 30 * escala and st[i, 4] > 2 and len(zona.query(Point(ce[i]), "intersects"))]
    letras = [i for i in ids if tam[i] > 6.5 * escala]
    if not letras or len(ids) > 25000:
        return []
    pts = ce[letras]
    arv = STRtree([Point(p) for p in pts])
    pai = list(range(len(letras)))

    def raiz(i):
        while pai[i] != i:
            pai[i] = pai[pai[i]]
            i = pai[i]
        return i
    for i, p in enumerate(pts):
        for j in arv.query(Point(p).buffer(max(tam[letras[i]] * 1.45, 15 * escala)), "intersects"):
            if j > i:
                pai[raiz(i)] = raiz(int(j))
    grupos = {}
    for i in range(len(letras)):
        grupos.setdefault(raiz(i), []).append(i)
    def copiar(eixo, d, nrm, u0, u1, alt):
        # copia tudo que é preto na faixa do texto, até o trecho de divisa embaixo dele: separar letra de linha
        # poderia comer um algarismo e trocar 18,75 por 8,75
        pontas = []
        for sinal, fim in ((-1, u0), (1, u1)):
            # algarismo colado na divisa não foi contado: avança enquanto houver tinta de letra logo adiante
            ate = fim + sinal * alt * .55
            for _ in range(7):
                u = ate + sinal * np.arange(0, alt * .8, .7)
                v = np.arange(-alt * .5, alt * .5, .7)
                px = eixo + d * u[:, None, None] + nrm * v[None, :, None]
                xi, yi = np.clip(px[..., 0].round().astype(int), 0, rot.shape[1] - 1), np.clip(px[..., 1].round().astype(int), 0, rot.shape[0] - 1)
                if (base[yi, xi] > 0).sum() < alt * .9:
                    break
                ate += sinal * alt * .6
            pontas.append(ate + sinal * alt * .45)
        meio = eixo + d * (pontas[0] + pontas[1]) / 2
        ml, mh = (pontas[1] - pontas[0]) / 2, alt * .78
        cantos = np.array([meio + d * u * ml + nrm * v * mh for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
        x0, y0 = np.floor(cantos.min(0)).astype(int) - 2
        x1, y1 = np.ceil(cantos.max(0)).astype(int) + 3
        if x0 < 0 or y0 < 0 or x1 >= rot.shape[1] or y1 >= rot.shape[0]:
            return None
        # algarismo de outro texto (a metragem do lote) que só esbarra na faixa fica de fora
        meus = cam["preto"][y0:y1, x0:x1].copy()
        for i in np.unique(rot0[y0:y1, x0:x1][meus > 0]):
            if solta[i] and max(st0[i, 2], st0[i, 3]) > alt * .5 and abs((ce0[i] - meio) @ nrm) > alt * .6:
                meus[rot0[y0:y1, x0:x1] == i] = 0
        m = np.where(meus > 0, np.maximum(cinza[y0:y1, x0:x1], 110), 0).astype(np.uint8)
        borda = cv2.dilate((m > 0).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        m = np.where((m == 0) & borda, np.minimum(cinza[y0:y1, x0:x1], 70), m).astype(np.uint8)
        m = cv2.resize(m, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        faixa = np.zeros_like(m)
        cv2.fillPoly(faixa, [np.int32((cantos - (x0, y0)) * 4)], 1)
        cont, _ = cv2.findContours(((m > 88) & (faixa > 0)).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        tracos = []
        for k in cont:
            k = cv2.approxPolyDP(k, .7, True)[:, 0, :]
            if len(k) > 2:
                tracos.append([[round((float(a) + .5) / 4 - .5 + int(x0), 2), round((float(b) + .5) / 4 - .5 + int(y0), 2)] for a, b in k])
        return dict(x=float(meio[0]), y=float(meio[1]), ang=_de_pe(math.degrees(math.atan2(d[1], d[0]))), size=alt * 1.05, tracos=tracos, meia=ml)

    saida = []
    for g in grupos.values():
        q = pts[g]
        c = q.mean(0)
        if not 2 <= len(g) <= 11:
            continue
        for _ in range(3):  # letra de outro texto que entrou no grupo fica fora da linha: tira e ajusta de novo
            _, _, vt = np.linalg.svd(q - c, full_matrices=False)
            fora = np.abs((q - c) @ vt[1] - np.median((q - c) @ vt[1]))
            if len(q) < 5 or fora.max() < np.median(tam[[letras[i] for i in g]]) * .42:
                break
            pior = int(fora.argmax())
            g = g[:pior] + g[pior + 1:]
            q = pts[g]
            c = q.mean(0)
        ao, at = (q - c) @ vt[0], (q - c) @ vt[1]
        alt = float(np.percentile(tam[[letras[i] for i in g]], 75))  # altura do algarismo neste texto
        if np.ptp(at) > alt * 1.2 or not alt * 1.2 < np.ptp(ao) < alt * 9:
            continue
        t = copiar(c + vt[1] * float(np.median(at)), vt[0], vt[1], ao.min(), ao.max(), alt)
        # cota fica encostada na divisa; mais longe que isso é pedaço da metragem
        if t and min(polis[k].exterior.distance(Point(t["x"], t["y"])) for k in range(len(polis))) < alt * 1.35:
            saida.append(t)
    if saida:  # metragem que passa por cima da divisa é maior que as cotas e fica deitada
        comum = float(np.median([t["size"] for t in saida]))
        saida = [t for t in saida if t["size"] < comum * 1.6 and not (abs(t["ang"]) < 3 and t["size"] > comum * 1.18)]
    if len(saida) < 6:
        return saida
    # cota tão grudada na divisa que nenhuma letra ficou solta: olha o meio de cada lado que ficou sem cota
    alt = float(np.median([t["size"] for t in saida])) / 1.05
    linha = cv2.dilate(retos | divisa, np.ones((3, 3), np.uint8))
    letra = (cam["preto"] > 0) & (linha == 0)
    H, W = letra.shape
    for p in polis:
        cs = np.array(p.exterior.coords)
        for a, b in zip(cs, cs[1:]):
            comp = float(np.hypot(*(b - a)))
            if comp < alt * 6:
                continue
            m, d = (a + b) / 2, (b - a) / comp
            nrm = np.array([-d[1], d[0]])
            if any(abs((t["x"] - m[0]) * d[0] + (t["y"] - m[1]) * d[1]) < t["meia"] + alt * 2
                   and abs((t["x"] - m[0]) * nrm[0] + (t["y"] - m[1]) * nrm[1]) < alt * 1.8 for t in saida):
                continue
            u, v = np.arange(-alt * 3, alt * 3, 1), np.arange(alt * .3, alt * 1.25, 1)
            for lado in (-1, 1):
                px = m + d * u[:, None, None] + nrm * lado * v[None, :, None]
                xi, yi = np.clip(px[..., 0].round().astype(int), 0, W - 1), np.clip(px[..., 1].round().astype(int), 0, H - 1)
                tinta = letra[yi, xi]
                # texto ocupa quase toda a extensão; um traço que cruza ocupa só um ponto
                if tinta.any(1).mean() > .5:
                    t = copiar(m + nrm * lado * alt * .72, d, nrm, -alt * 2.6, alt * 2.6, alt)
                    if t:
                        saida.append(t)
                    break
    return saida


def ler_linha(rgb, x, y, larg, alt):
    """Relê uma linha de texto do carimbo por inteiro, com folga para os lados."""
    m = _matriz(x, y, 0, 3, int(larg * 3), int(alt * 3 * 2.2))
    img = cv2.warpAffine(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), m, (int(larg * 3), int(alt * 3 * 2.2)), flags=cv2.INTER_CUBIC, borderValue=255)
    return " ".join(g["t"] for g in _tesseract(img, 7) if g["conf"] > 40)


def metragens(rgb, cam, polis, escala, folga=0):
    """Várias leituras da metragem escrita em cada lote. Devolve, por lote, os textos lidos com a posição."""
    base = cam["preto"].copy()
    for p in polis:
        cv2.polylines(base, [np.int32(p.exterior.coords)], True, 0, max(3, round(5 * escala)))
    letras, _ = separar(base, escala * 1.6)
    preto = _cinza(rgb, letras)
    H, W = preto.shape

    def um(p):
        x0, y0, x1, y1 = (int(v) for v in p.bounds)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1 + 1, W), min(y1 + 1, H)
        if folga:  # metragem escrita em parte para fora do lote
            p = p.buffer(folga)
            x0, y0, x1, y1 = (int(v) for v in p.bounds)
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1 + 1, W), min(y1 + 1, H)
        rec, masc = preto[y0:y1, x0:x1].copy(), np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillPoly(masc, [np.int32(np.array(p.exterior.coords) - (x0, y0))], 1)
        rec[masc == 0] = 255
        saida = []
        for esc in (1.5, 2, 2.6):
            img = cv2.copyMakeBorder(cv2.resize(rec, None, fx=esc, fy=esc, interpolation=cv2.INTER_CUBIC), 20, 20, 20, 20,
                                     cv2.BORDER_CONSTANT, value=255)
            for psm in (11, 6):
                for g in _tesseract(img, psm, "0123456789.,m²"):
                    saida.append(dict(t=g["t"], conf=g["conf"], x=(g["x0"] + g["x1"]) / 2 / esc + x0 - 20 / esc,
                                      y=(g["y0"] + g["y1"]) / 2 / esc + y0 - 20 / esc, size=g["h"] / esc, larg=(g["x1"] - g["x0"]) / esc, ang=0))
        return saida

    with ThreadPoolExecutor(max(2, min(os.cpu_count() or 2, 8))) as ex:
        return list(ex.map(um, polis))
