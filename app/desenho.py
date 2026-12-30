"""Desenha a folha humanizada em SVG e exporta em PDF e PNG."""
import io
import math
import random
import re
from html import escape

from shapely import STRtree, affinity, get_parts, unary_union
from shapely.geometry import LineString, Point, Polygon, box

from .analise import centro, com_unidade, formatar, metros, limpo, poligono

L, A = 1684, 1190  # A2 em pontos, paisagem
MARGEM, PAINEL, RODAPE = 36, 372, 236
FONTE = "Open Sans, Lato, Arial, sans-serif"

PALETAS = {
    "natural": dict(nome="Natural", fundo="#c9d8a5", mancha="#bccf94", via="#8d9094", calcada="#e4dfd3", texto="#2d3a2e",
                    destaque="#2f6b4a", lotes=["#f3e3bd", "#f0d3ae", "#ece0c8", "#f5dcb8", "#e8d6b0", "#f2e6cd"]),
    "vivo": dict(nome="Vivo", fundo="#b9dc8e", mancha="#a9d17a", via="#777c85", calcada="#efece6", texto="#22313f",
                 destaque="#d1602b", lotes=["#ffd98a", "#ffc49b", "#b9e0ee", "#f7b9c0", "#d7c8ef", "#cdebb5"]),
    "claro": dict(nome="Claro", fundo="#e6ebdd", mancha="#dbe3cf", via="#b4b8bd", calcada="#f7f6f2", texto="#303840",
                  destaque="#46606f", lotes=["#ffffff", "#faf6ee", "#f4f6f8", "#fbf8f2", "#f6f3ee", "#f8faf6"]),
}
CORES = {"verde": "#7fb35a", "lazer": "#a5cc6b", "institucional": "#c4b8d6", "agua": "#7dbfdc", "outro": "#ddd6c6"}
NOMES = {"verde": "Área verde", "lazer": "Lazer", "institucional": "Institucional", "agua": "Água", "outro": "Outras áreas"}

SIMBOLOS = """<defs>
<g id="arv1"><circle cx="1.6" cy="2" r="5" fill="#1d3314" opacity=".28"/><circle r="5" fill="#4f8a3a"/><circle cx="-1.2" cy="-1.3" r="3.4" fill="#6aa84c"/><circle cx="-1.9" cy="-2" r="1.6" fill="#92c86d"/></g>
<g id="arv2"><circle cx="1.6" cy="2" r="4.6" fill="#1d3314" opacity=".28"/><circle r="4.6" fill="#3f7a3c"/><circle cx="-1" cy="-1.2" r="3" fill="#579650"/><circle cx="1.4" cy=".8" r="1.3" fill="#6fae62"/></g>
<g id="arv3"><circle cx="1.4" cy="1.8" r="3.8" fill="#1d3314" opacity=".25"/><circle r="3.8" fill="#7da542"/><circle cx="-.9" cy="-1" r="2.3" fill="#a3c765"/></g>
</defs>"""


def _d(p):
    """Polígono shapely para o atributo d de um path."""
    s = []
    for g in get_parts(p):
        if g.geom_type != "Polygon":
            continue
        for r in [g.exterior, *g.interiors]:
            s.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in r.coords[:-1]) + "Z")
    return "".join(s)


def _texto(x, y, t, tam, cor, peso=400, ang=0, ancora="middle", halo=None, extra=""):
    giro = f' transform="rotate({ang:.1f} {x:.1f} {y:.1f})"' if abs(ang) > .5 else ""
    base = (f'x="{x:.1f}" y="{y + tam * .36:.1f}" font-size="{tam:.1f}" font-weight="{peso}" '
            f'text-anchor="{ancora}"{giro}')
    s = ""
    if halo:
        s = (f'<text {base} fill="{halo}" stroke="{halo}" stroke-width="{tam * .22:.1f}" stroke-linejoin="round" '
             f'opacity=".85">{escape(t)}</text>')
    return s + f'<text {base} fill="{cor}"{extra}>{escape(t)}</text>'


def _quebrar(t, n):
    linhas, atual = [], ""
    for p in t.split():
        if atual and len(atual) + len(p) + 1 > n:
            linhas.append(atual)
            atual = p
        else:
            atual = f"{atual} {p}".strip()
    return linhas + [atual] if atual else linhas


def _natural(f):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", f"{f['quadra']}|{f['numero']}")]


def resumo(proj):
    lotes = [f for f in proj["faces"] if f["tipo"] == "lote"]
    areas = []
    for f in lotes:
        try:
            areas.append(metros(f["area"]) if f["area"] else f["area_calc"])
        except ValueError:
            areas.append(None)
    ok = [a for a in areas if a]
    return dict(lotes=len(lotes), quadras=len({f["quadra"] for f in lotes if f["quadra"]}),
                menor=min(ok) if ok else None, maior=max(ok) if ok else None,
                total=sum(ok) if ok and len(ok) == len(lotes) else None,
                calculadas=sum(1 for f in lotes if not f["area"] and f["area_calc"]))


def svg(proj, edicao=False, original=None):
    cfg = proj["config"]
    cor = PALETAS.get(cfg["paleta"], PALETAS["natural"])
    ativos = [f for f in proj["faces"] if f["tipo"] not in ("ignorar", "juntada")]
    orig = {f["id"]: poligono(f) for f in proj["faces"]}
    base = [orig[f["id"]] for f in ativos] or [box(0, 0, proj["w"], proj["h"])]
    x0, y0, x1, y1 = unary_union(base).bounds
    folga = max(x1 - x0, y1 - y0) * .045
    ruas = [t for t in proj["textos"] if t["tipo"] == "rua" and not t["oculto"]
            and x0 - folga * 2 < t["x"] < x1 + folga * 2 and y0 - folga * 2 < t["y"] < y1 + folga * 2]
    for t in ruas:  # as ruas do contorno também precisam caber
        x0, x1 = min(x0, t["x"] - t["size"]), max(x1, t["x"] + t["size"])
        y0, y1 = min(y0, t["y"] - t["size"]), max(y1, t["y"] + t["size"])
    x0, y0, x1, y1 = x0 - folga, y0 - folga, x1 + folga, y1 + folga
    em_pe = (y1 - y0) > (x1 - x0) * 1.15
    LF, AF = (A, L) if em_pe else (L, A)
    topo = MARGEM
    if em_pe:
        topo = MARGEM + 96
        larg_mapa, alt_mapa = LF - MARGEM * 2, AF - topo - MARGEM * 1.5 - RODAPE
    else:
        larg_mapa, alt_mapa = LF - PAINEL - MARGEM * 2.5, AF - MARGEM * 2
    k = min(larg_mapa / (x1 - x0), alt_mapa / (y1 - y0))
    dx = MARGEM + (larg_mapa - (x1 - x0) * k) / 2 - x0 * k
    dy = topo + (alt_mapa - (y1 - y0) * k) / 2 - y0 * k

    def tr(p):
        return affinity.affine_transform(p, [k, 0, 0, k, dx, dy])

    geo = {i: tr(p) for i, p in orig.items()}
    lotes = [f for f in ativos if f["tipo"] == "lote"]
    ref = sorted(geo[f["id"]].area for f in lotes)[len(lotes) // 2] ** .5 if lotes else 60
    quadro = box(MARGEM, topo, MARGEM + larg_mapa, topo + alt_mapa)

    s = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 {LF} {AF}" '
         f'width="{LF}" height="{AF}" font-family="{FONTE}">', SIMBOLOS,
         f'<clipPath id="q"><rect x="{MARGEM}" y="{topo}" width="{larg_mapa:.0f}" height="{alt_mapa:.0f}" rx="10"/></clipPath>',
         f'<rect width="{LF}" height="{AF}" fill="#fff"/><g clip-path="url(#q)">',
         f'<rect x="{MARGEM}" y="{topo}" width="{larg_mapa:.0f}" height="{alt_mapa:.0f}" fill="{cor["fundo"]}"/>']
    sorte = random.Random(7)
    for _ in range(26):
        s.append(f'<ellipse cx="{sorte.uniform(0, larg_mapa):.0f}" cy="{sorte.uniform(0, AF):.0f}" rx="{sorte.uniform(50, 170):.0f}" '
                 f'ry="{sorte.uniform(30, 90):.0f}" fill="{cor["mancha"]}" opacity=".5"/>')

    solo = [geo[f["id"]] for f in ativos if f["tipo"] != "via"]
    blocos = unary_union([p.buffer(.4) for p in solo]) if solo else box(0, 0, 0, 0)
    vias = _ruas(blocos, [(t["x"] * k + dx, t["y"] * k + dy, t["ang"]) for t in ruas], ref,
                 [geo[f["id"]] for f in ativos if f["tipo"] == "via"])
    calcada = blocos.buffer(ref * .055, join_style="mitre")
    if lotes:
        s.append(f'<path d="{_d(vias.buffer(ref * .05))}" fill="{cor["calcada"]}"/>')
        s.append(f'<path d="{_d(vias)}" fill="{cor["via"]}" fill-rule="evenodd"/>')
        s.append(f'<path d="{_d(calcada)}" fill="{cor["calcada"]}" fill-rule="evenodd"/>')
    s.append(f'<path d="{_d(affinity.translate(blocos, 2.2, 2.8))}" fill="#000" opacity=".2" fill-rule="evenodd"/>')

    ordem = {q: i for i, q in enumerate(sorted({f["quadra"] for f in lotes}))}
    for f in ativos:
        p = geo[f["id"]]
        if f["tipo"] == "via":
            fill = "none"
        elif f["tipo"] == "lote":
            fill = cor["lotes"][ordem[f["quadra"]] % len(cor["lotes"])]
        else:
            fill = CORES.get(f["tipo"], CORES["outro"])
        s.append(f'<path data-face="{f["id"]}" d="{_d(p)}" fill="{fill}" fill-rule="evenodd" '
                 f'stroke="{"#8a7a5c" if f["tipo"] == "lote" else "#fff"}" stroke-width="{.9 if f["tipo"] == "lote" else 1.2}" stroke-linejoin="round"/>')

    # tudo que é texto do projeto; árvores não podem cobrir
    escritos, reservas = [], []

    def escrever(x, y, t, tam, *a, **kw):
        escritos.append(_texto(x, y, t, tam, *a, **kw))
        w = len(t) * tam * .33
        ang = math.radians(kw.get("ang", 0))
        reservas.append(LineString([(x - w * math.cos(ang), y - w * math.sin(ang)),
                                    (x + w * math.cos(ang), y + w * math.sin(ang))]).buffer(tam * .9))

    for f in lotes:
        p = geo[f["id"]]
        cx, cy, r = centro(p)
        area = f["area"] or (formatar(f["area_calc"]) if f["area_calc"] else "")
        tam = min(r * .62, 21)
        if f["numero"]:
            sobe = r * .3 if area and cfg["areas"] else 0
            escritos.append(f'<circle cx="{cx:.1f}" cy="{cy - sobe:.1f}" r="{tam * (.78 if len(f["numero"]) < 3 else .95):.1f}" fill="{cor["destaque"]}"/>')
            escritos.append(_texto(cx, cy - sobe, f["numero"], tam * .82, "#fff", 700))
        if area and cfg["areas"]:
            rot = com_unidade(area) + ("" if f["area"] else "*")
            ta = min(r * 1.75 / (len(rot) * .56), r * .42, 13)
            escritos.append(_texto(cx, cy + r * .58, rot, ta, cor["texto"], 600))
    for f in ativos:
        if f["tipo"] in ("lote", "via"):
            continue
        p = geo[f["id"]]
        cx, cy, r = centro(p)
        nome = f["nome"] or NOMES.get(f["tipo"], "")
        minx, miny, maxx, maxy = p.bounds
        espaco = max((LineString([(minx, cy), (maxx, cy)]).intersection(p)).length, r)
        partes = _quebrar(nome, 14 if espaco < 220 else 30)
        tam = min(espaco * .82 / (max(map(len, partes), default=1) * .62), r * .4, 22)
        n = len(partes)
        for i, t in enumerate(partes):
            escrever(cx, cy + (i - (n - 1) / 2) * tam * 1.15 - (tam * .5 if f["area"] else 0), t, tam, "#fff", 700,
                     halo="#3b5a2a" if f["tipo"] in ("verde", "lazer") else "#4d4d5c")
        if f["area"]:
            escrever(cx, cy + n * tam * .6 + tam * .35, com_unidade(f["area"]), tam * .72, "#fff", 600,
                     halo="#3b5a2a" if f["tipo"] in ("verde", "lazer") else "#4d4d5c")
    for t in proj["textos"]:
        x, y = t["x"] * k + dx, t["y"] * k + dy
        if not quadro.contains(Point(x, y)):
            continue
        ang = (t["ang"] + 90) % 180 - 90 if abs(abs(t["ang"]) - 90) > 1 else -90
        marca = f' data-texto="{t["id"]}"' if edicao else ""
        if t["tipo"] == "medida" and cfg["medidas"] and (edicao or not t["oculto"]) and solo:
            if blocos.distance(Point(x, y)) > ref * .5:
                continue
            tam = max(min(t["size"] * k, 11), 6.8)
            if t["oculto"]:
                marca += ' opacity=".25" text-decoration="line-through"'
            if t.get("desenho") and not t["t"]:  # cota copiada do projeto
                escritos.append(f'<g{marca}><circle cx="{x:.1f}" cy="{y:.1f}" r="{t["size"] * k:.1f}" fill="#fff" fill-opacity="0"/>'
                                f'<path transform="translate({dx:.2f} {dy:.2f}) scale({k:.4f})" d="{t["desenho"]}" fill="{cor["texto"]}" fill-rule="evenodd"/></g>')
            else:
                escritos.append(_texto(x, y, t["t"], tam, cor["texto"], 500, ang, extra=marca))
        elif t["tipo"] == "rua" and not t["oculto"]:
            escrever(x, y, t["t"], max(min(t["size"] * k * 1.05, 19), 9), "#fff", 700, ang=ang, halo="#55585e", extra=marca)
        elif t["tipo"] == "quadra" and not t["oculto"]:
            tam = max(min(t["size"] * k * .8, 14), 8)
            nome = f"QUADRA {t['valor']}"
            w = len(nome) * tam * .74 + tam
            escritos.append(f'<g transform="rotate({ang:.1f} {x:.1f} {y:.1f})"><rect x="{x - w / 2:.1f}" y="{y - tam * .85:.1f}" width="{w:.1f}" '
                            f'height="{tam * 1.7:.1f}" rx="{tam * .85:.1f}" fill="#fff" stroke="{cor["destaque"]}" stroke-width="1.3"/>'
                            + _texto(x, y, nome, tam, cor["destaque"], 700) + "</g>")

    if cfg["arvores"]:
        proibido = unary_union(reservas) if reservas else None
        verdes = [geo[f["id"]] for f in ativos if f["tipo"] in ("verde", "lazer")]
        fora = quadro.buffer(-14).difference(vias.union(blocos).buffer(ref * .16)) if lotes else None
        for regiao, dens, lim in [(unary_union(verdes).buffer(-6) if verdes else None, 260, 700), (fora, 1500, 260)]:
            if regiao is None or regiao.is_empty:
                continue
            s.append(_arvores(regiao.difference(proibido) if proibido else regiao, sorte, dens, lim))
    s += escritos
    if original:
        s.append(f'<image href="{original}" x="{dx:.1f}" y="{dy:.1f}" width="{proj["w"] * k:.1f}" height="{proj["h"] * k:.1f}" preserveAspectRatio="none"/>')
    if edicao:
        for f in sorted((f for f in proj["faces"] if f["tipo"] != "juntada"), key=lambda f: -geo[f["id"]].area):
            s.append(f'<path class="face" data-id="{f["id"]}" d="{_d(geo[f["id"]])}" fill="#fff" fill-opacity="0" fill-rule="evenodd"/>')
    s.append("</g>")
    s.append(_faixas(proj, cor, k, LF, AF) if em_pe else _painel(proj, cor, k, L - PAINEL - MARGEM * .8))
    s.append("</svg>")
    return "".join(s)


def _ruas(blocos, nomes, ref, faces_via):
    """Só há rua entre quadras vizinhas, onde o projeto escreve um nome de rua ou onde a face foi marcada como via."""
    partes = [blocos.buffer(ref * 1.1).buffer(-ref * 1.1), *faces_via]
    for x, y, ang in nomes:
        p, a = Point(x, y), math.radians(ang)
        meia = min(max(blocos.distance(p), ref * .2), ref * .75)
        eixo = LineString([(x - 4000 * math.cos(a), y - 4000 * math.sin(a)), (x + 4000 * math.cos(a), y + 4000 * math.sin(a))])
        for trecho in get_parts(eixo.intersection(blocos.buffer(meia + ref * .35))):
            if trecho.distance(p) < 1:
                partes.append(trecho.buffer(meia, cap_style="flat"))
    uniao = unary_union(partes)
    total = uniao.union(blocos)  # sobras pequenas cercadas por rua também são rua
    furos = [Polygon(r) for g in get_parts(total) if g.geom_type == "Polygon" for r in g.interiors]
    return unary_union([uniao, *(f for f in furos if f.area < ref * ref * 2)])


def _arvores(regiao, sorte, dens, lim):
    if regiao.is_empty:
        return ""
    x0, y0, x1, y1 = regiao.bounds
    pts, saida = [], []
    alvo = min(int(regiao.area / dens), lim)
    from shapely import prepare
    prepare(regiao)
    for _ in range(alvo * 14):
        if len(pts) >= alvo:
            break
        x, y = sorte.uniform(x0, x1), sorte.uniform(y0, y1)
        if any((x - a) ** 2 + (y - b) ** 2 < 95 for a, b in pts) or not regiao.contains(Point(x, y)):
            continue
        pts.append((x, y))
    for x, y in sorted(pts, key=lambda p: p[1]):
        saida.append(f'<use xlink:href="#arv{sorte.choice("1123")}" transform="translate({x:.1f} {y:.1f}) scale({sorte.uniform(.85, 1.5):.2f})"/>')
    return "".join(saida)


def _numeros(proj, r):
    linhas = [("Lotes", str(r["lotes"]))]
    if r["quadras"]:
        linhas.append(("Quadras", str(r["quadras"])))
    if r["menor"]:
        linhas += [("Menor lote", formatar(r["menor"]) + " m²"), ("Maior lote", formatar(r["maior"]) + " m²")]
    if r["total"]:
        linhas.append(("Soma dos lotes", formatar(r["total"]) + " m²"))
    for f in proj["faces"]:
        if f["tipo"] in NOMES and f["area"] and len(linhas) < 10:
            nome = f["nome"] or NOMES[f["tipo"]]
            nome = nome.capitalize() if len(nome) > 4 else nome
            linhas.append((nome if len(nome) < 24 else nome[:22] + "…", com_unidade(f["area"])))
    return linhas


def _legenda(proj, r, cor):
    itens = [("Lotes", cor["lotes"][0])] if r["lotes"] else []
    itens += [(NOMES[t], CORES[t]) for t in NOMES if any(f["tipo"] == t for f in proj["faces"])]
    return itens + ([("Ruas", cor["via"])] if r["lotes"] else [])


def _observacao(r):
    obs = "Imagem ilustrativa. Medidas, áreas e numeração conforme o projeto enviado. Consulte o projeto aprovado e o memorial descritivo."
    return obs + (" * Área calculada pelo desenho, não escrita no projeto." if r["calculadas"] else "")


def _escala_e_norte(proj, cor, k, x, y, larg):
    cfg, s = proj["config"], []
    if proj["metro"]:
        por_m = k / proj["metro"]
        passo = next((v for v in (5, 10, 20, 25, 50, 100, 200, 500, 1000, 2000) if v * por_m > 90), 2000)
        w = passo * por_m
        if w < larg * .75:
            s.append(f'<rect x="{x + 4}" y="{y}" width="{w / 2:.1f}" height="7" fill="{cor["texto"]}"/>'
                     f'<rect x="{x + 4}" y="{y}" width="{w:.1f}" height="7" fill="none" stroke="{cor["texto"]}" stroke-width="1.2"/>')
            s.append(_texto(x + 4, y + 20, "0", 13, cor["texto"], ancora="start"))
            s.append(_texto(x + 4 + w, y + 20, f"{passo} m", 13, cor["texto"]))
    if cfg["norte"] is not None:
        nx, ny = x + larg - 40, y + 4
        s.append(f'<g transform="rotate({cfg["norte"]} {nx} {ny})"><path d="M{nx},{ny - 32}L{nx + 13},{ny + 18}L{nx},{ny + 8}Z" fill="{cor["destaque"]}"/>'
                 f'<path d="M{nx},{ny - 32}L{nx - 13},{ny + 18}L{nx},{ny + 8}Z" fill="#fff" stroke="{cor["destaque"]}" stroke-width="1.3"/>'
                 + _texto(nx, ny - 42, "N", 17, cor["destaque"], 700) + "</g>")
    return "".join(s)


def _faixas(proj, cor, k, LF, AF):
    """Folha em pé: título em cima, dados embaixo."""
    cfg, r = proj["config"], resumo(proj)
    larg = LF - MARGEM * 2
    titulo = cfg["titulo"] or "Loteamento"
    tam = min(38, (larg - 60) / (len(titulo) * .62))
    s = [f'<rect x="{MARGEM}" y="{MARGEM}" width="{larg}" height="84" rx="10" fill="{cor["destaque"]}"/>',
         _texto(MARGEM + 28, MARGEM + (32 if cfg["local"] else 42), titulo, tam, "#fff", 700, ancora="start")]
    if cfg["local"]:
        s.append(_texto(MARGEM + 28, MARGEM + 64, cfg["local"], 17, "#fff", ancora="start"))
    y0 = AF - RODAPE - MARGEM * .4
    c1, c2, c3 = MARGEM, MARGEM + 440, MARGEM + 790
    y = y0
    linhas = _numeros(proj, r)
    passo = min(29, (RODAPE - 24) / max(len(linhas), 1))
    for a, b in linhas:
        s.append(_texto(c1 + 4, y, a, 15, cor["texto"], ancora="start"))
        s.append(_texto(c1 + 396, y, b, 16, cor["texto"], 700, ancora="end"))
        s.append(f'<line x1="{c1}" x2="{c1 + 400}" y1="{y + passo / 2:.1f}" y2="{y + passo / 2:.1f}" stroke="#d9d9d2"/>')
        y += passo
    s.append(_texto(c2, y0, "Legenda", 18, cor["destaque"], 700, ancora="start"))
    itens = _legenda(proj, r, cor)
    for i, (n, c) in enumerate(itens):
        px, py = c2 + (i % 2) * 150, y0 + 32 + (i // 2) * 28
        s.append(f'<rect x="{px}" y="{py - 9}" width="26" height="18" rx="4" fill="{c}" stroke="#8a7a5c" stroke-width=".8"/>')
        s.append(_texto(px + 34, py, n, 14, cor["texto"], ancora="start"))
    s.append(_escala_e_norte(proj, cor, k, c2 - 4, y0 + 160, 310))
    contato = [t.strip() for t in cfg["contato"].split("\n") if t.strip()][:4]
    w3 = LF - MARGEM - c3
    if contato:
        s.append(f'<rect x="{c3}" y="{y0 - 16}" width="{w3}" height="{len(contato) * 25 + 22}" rx="10" fill="#f3f2ec"/>')
        for i, t in enumerate(contato):
            s.append(_texto(c3 + 18, y0 + 8 + i * 25, t, min(16.5, (w3 - 36) / (len(t) * .58)), cor["texto"], 700 if i == 0 else 400, ancora="start"))
    notas = _quebrar(_observacao(r), 54)
    for i, t in enumerate(notas):
        s.append(_texto(c3, AF - MARGEM - (len(notas) - i) * 15 + 4, t, 11.5, "#6c6f6a", ancora="start"))
    return "".join(s)


def _painel(proj, cor, k, x):
    cfg, r = proj["config"], resumo(proj)
    larg, y, s = PAINEL, MARGEM, []
    titulo = _quebrar(cfg["titulo"] or "Loteamento", 17)[:4]
    alto = 58 + len(titulo) * 38 + (26 if cfg["local"] else 0)
    s.append(f'<rect x="{x}" y="{y}" width="{larg}" height="{alto}" rx="10" fill="{cor["destaque"]}"/>')
    ty = y + 48
    for t in titulo:
        tam = min(32, (larg - 48) / (max(len(t), 1) * .6))
        s.append(_texto(x + 24, ty, t, tam, "#fff", 700, ancora="start"))
        ty += 38
    if cfg["local"]:
        s.append(_texto(x + 24, ty, cfg["local"], min(16, (larg - 48) / (len(cfg["local"]) * .56)), "#fff", 400, ancora="start"))
    y += alto + 34

    linhas = _numeros(proj, r)
    for a, b in linhas:
        s.append(_texto(x + 4, y, a, 16, cor["texto"], 400, ancora="start"))
        s.append(_texto(x + larg - 4, y, b, 17, cor["texto"], 700, ancora="end"))
        s.append(f'<line x1="{x}" x2="{x + larg}" y1="{y + 18}" y2="{y + 18}" stroke="#d9d9d2"/>')
        y += 37

    y += 16
    s.append(_texto(x + 4, y, "Legenda", 18, cor["destaque"], 700, ancora="start"))
    y += 32
    itens = _legenda(proj, r, cor)
    for i, (n, c) in enumerate(itens):
        px, py = x + 4 + (i % 2) * larg / 2, y + (i // 2) * 30
        s.append(f'<rect x="{px}" y="{py - 9}" width="26" height="18" rx="4" fill="{c}" stroke="#8a7a5c" stroke-width=".8"/>')
        s.append(_texto(px + 36, py, n, 15, cor["texto"], ancora="start"))
    y += (len(itens) + 1) // 2 * 30 + 34

    s.append(_escala_e_norte(proj, cor, k, x, y, larg))

    pe = A - MARGEM
    obs = _observacao(r)
    notas = _quebrar(obs, 58)
    for i, t in enumerate(notas):
        s.append(_texto(x + 4, pe - (len(notas) - i) * 15 + 4, t, 11.5, "#6c6f6a", ancora="start"))
    pe -= len(notas) * 15 + 20
    contato = [t.strip() for t in cfg["contato"].split("\n") if t.strip()][:4]
    if contato:
        topo = pe - len(contato) * 25 - 22
        s.append(f'<rect x="{x}" y="{topo}" width="{larg}" height="{pe - topo}" rx="10" fill="#f3f2ec"/>')
        for i, t in enumerate(contato):
            s.append(_texto(x + 20, topo + 24 + i * 25, t, min(16.5, (larg - 40) / (len(t) * .58)), cor["texto"], 700 if i == 0 else 400, ancora="start"))
    return "".join(s)


def tabela(proj):
    """Páginas com a relação de lotes."""
    cor = PALETAS.get(proj["config"]["paleta"], PALETAS["natural"])
    lotes = sorted((f for f in proj["faces"] if f["tipo"] == "lote"), key=lambda f: [str(type(p)) + str(p).zfill(6) for p in _natural(f)])
    cols, por_col = 4, 36
    com_quadra = any(f["quadra"] for f in lotes)
    paginas = []
    for ini in range(0, len(lotes), cols * por_col):
        s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {L} {A}" width="{L}" height="{A}" font-family="{FONTE}"><rect width="{L}" height="{A}" fill="#fff"/>',
             _texto(MARGEM, 58, f"Relação de lotes · {proj['config']['titulo'] or 'Loteamento'}", 28, cor["destaque"], 700, ancora="start")]
        w = (L - MARGEM * 2 - 30 * (cols - 1)) / cols
        for i, f in enumerate(lotes[ini:ini + cols * por_col]):
            x, y = MARGEM + (i // por_col) * (w + 30), 145 + (i % por_col) * 27
            if i % por_col == 0:
                for px, t, anc in ((8, "Quadra" if com_quadra else "", "start"), (w * .38 if com_quadra else 8, "Lote", "start"), (w - 8, "Área (m²)", "end")):
                    s.append(_texto(x + px, 114, t, 15, cor["texto"], 700, ancora=anc))
            if i % 2 == 0:
                s.append(f'<rect x="{x}" y="{y - 13.5}" width="{w}" height="27" fill="#f3f2ec"/>')
            area = f["area"] or (formatar(f["area_calc"]) + "*" if f["area_calc"] else "—")
            for px, t, anc in ((8, (f["quadra"] or "—") if com_quadra else "", "start"), (w * .38 if com_quadra else 8, f["numero"] or "—", "start"), (w - 8, area, "end")):
                s.append(_texto(x + px, y, t, 15, cor["texto"], ancora=anc))
        if any(not f["area"] and f["area_calc"] for f in lotes):
            s.append(_texto(MARGEM, A - 24, "* Área calculada pelo desenho, não escrita no projeto.", 13, "#6c6f6a", ancora="start"))
        paginas.append("".join(s) + "</svg>")
    return paginas


def pdf(proj):
    import cairosvg
    from pypdf import PdfReader, PdfWriter

    saida = PdfWriter()
    for pg in [svg(proj), *(tabela(proj) if proj["config"]["tabela"] else [])]:
        saida.append(PdfReader(io.BytesIO(cairosvg.svg2pdf(bytestring=pg.encode(), dpi=72))))
    buf = io.BytesIO()
    saida.write(buf)
    return buf.getvalue()


def png(proj):
    import cairosvg
    return cairosvg.svg2png(bytestring=svg(proj).encode(), output_width=4200)
