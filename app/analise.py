"""Transforma linhas e textos do projeto em lotes, quadras, áreas e medidas.

Regra principal: número, medida e área escritos no projeto são copiados como estão. O que for
calculado pelo desenho fica marcado como calculado.
"""
import re
import statistics
import unicodedata

from shapely import STRtree, get_parts, maximum_inscribed_circle, polygonize, unary_union
from shapely.geometry import LineString, Point, Polygon

RE_AREA = re.compile(r"(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)\s*m\s*(?:²|2\b)", re.I)
RE_LOTE = re.compile(r"^(LOTES?|LTS?|L)?[\s.:\-]*(?:N[º°.]\s*)?(\d{1,3}(?:-?[A-Z])?)$")
RE_MEDIDA = re.compile(r"^(?:[RD]\s*=\s*)?\d{1,4}[.,]\d{1,3}\s*m?$", re.I)
RE_QUADRA = re.compile(r"^(QUADRA|QUAD\.?|QDA?\.?|Q\.?)[\s.:\-]*([A-Z]{1,2}|\d{1,3}[A-Z]?)$")
RE_RUA = re.compile(r"^(RUA|R\.|AV\.?|AVENIDA|ALAMEDA|AL\.|TRAVESSA|TV\.|RODOVIA|ROD\.|ESTRADA|VIA|VIELA|MARGINAL|"
                    r"ANEL|BR[\s-]?\d|MS[\s-]?\d)(?![A-Z])")
RE_ESCALA = re.compile(r"1\s*[:/]\s*(\d{1,2}\.?\d{3}|\d{3})\b")
RE_CARIMBO = re.compile(r"ESCALA|PROPRIET|RESPONS|CREA|CAU\b|PRANCHA|FOLHA|MATR[IÍ]CULA|DESENHO|LEGENDA|QUADRO DE")
TIPOS_AREA = [
    ("verde", re.compile(r"VERDE|\bAPP\b|PRESERVA|RESERVA|MATA|PRACA|JARDIM|BOSQUE|PARQUE")),
    ("lazer", re.compile(r"LAZER|RECREA|ESPORT|CLUBE|PLAYGROUND|QUADRA POLI")),
    ("institucional", re.compile(r"INSTITUC|EQUIPAMENTO|PORTARIA|ADMINISTRA")),
    ("agua", re.compile(r"\bLAGO|LAGOA|CORREGO|\bRIO\b|REPRESA|ACUDE")),
]


def limpo(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.upper()) if not unicodedata.combining(c)).strip()


def valor(txt):
    """'1.250,50' e '1250.50' viram 1250.5."""
    if "," in txt:
        txt = txt.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", txt):
        txt = txt.replace(".", "")
    return float(txt)


def formatar(v):
    return f"{v:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def interpretar(textos):
    for i, t in enumerate(textos):
        t["id"] = i
        s = limpo(t["t"])
        t["tipo"] = "outro"
        area = RE_AREA.search(t["t"])
        resto = limpo(RE_AREA.sub("", t["t"])).strip(" -–:=/") if area else s
        if area:
            t["area"] = area.group(1)
            resto = re.sub(r"\s*\b(AREA|A)\s*[:=]?\s*$", "", resto).strip(" -–:=/")
            t["tipo"] = "area"
        lote = RE_LOTE.match(resto)
        quadra = RE_QUADRA.match(s)
        if quadra:
            t.update(tipo="quadra", valor=quadra.group(2))
        elif lote:
            t.update(tipo="lote", valor=lote.group(2), explicito=bool(lote.group(1)))
        elif RE_CARIMBO.search(s):
            t["tipo"] = "carimbo"
        elif RE_RUA.match(s):
            t["tipo"] = "rua"
        elif not area and RE_MEDIDA.match(s):
            t["tipo"] = "medida"
        else:
            for nome, exp in TIPOS_AREA:
                if exp.search(s) and len(s) < 60:
                    t.update(tipo="rotulo", valor=nome)
                    break
    return textos


def _faces(linhas, estilos):
    segs = []
    for e in estilos:
        for pts in linhas[e]:
            pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
            if len(pts) < 2:
                continue
            if pts[0] != pts[-1]:  # prolonga as pontas para fechar pequenas falhas do desenho
                def ponta(a, b, d=.4):
                    n = ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** .5
                    return (a[0] + (a[0] - b[0]) / n * d, a[1] + (a[1] - b[1]) / n * d)
                pts = [ponta(pts[0], pts[1]), *pts[1:-1], ponta(pts[-1], pts[-2])]
            segs.append(LineString(pts))
    if not segs:
        return []
    return [p for p in get_parts(polygonize(list(get_parts(unary_union(segs))))) if p.area > 4]


def _dentro(faces, textos):
    if not faces or not textos:
        return {}
    pares = STRtree(faces).query([Point(t["x"], t["y"]) for t in textos], predicate="within")
    saida = {}
    for i, f in zip(*pares):
        saida.setdefault(int(f), []).append(textos[int(i)])
    return saida


def _avaliar(faces, textos, area_folha):
    """Boa combinação de linhas: muitos lotes com um número só, inteiros, com pouco picotado."""
    por_face = _dentro(faces, [t for t in textos if t["tipo"] in ("lote", "rotulo")])
    lotes = [faces[f].area for f, ts in por_face.items() if sum(t["tipo"] == "lote" for t in ts) == 1]
    if not lotes:
        return (0, 0, 0)
    med = statistics.median(lotes)
    bons = [a for a in lotes if med * .15 < a < med * 8]
    rot = sum(1 for f, ts in por_face.items()
              if any(t["tipo"] == "rotulo" for t in ts) and med * .4 < faces[f].area < area_folha * .3)
    return (len(bons) + rot, round(sum(bons)), -len(faces))


def escolher_estilos(linhas, textos, area_folha):
    def tam(e):
        return sum(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** .5 for l in linhas[e] for a, b in zip(l, l[1:]))
    estilos = sorted(linhas, key=tam, reverse=True)[:14]
    cache = {}

    def nota(c):
        c = frozenset(c)
        if c not in cache:
            cache[c] = _avaliar(_faces(linhas, c), textos, area_folha)
        return cache[c]

    def melhorar(atual):
        while True:
            opcoes = [atual ^ {e} for e in estilos if atual ^ {e}]
            melhor = max(opcoes, key=nota, default=atual)
            if nota(melhor) <= nota(atual):
                return atual
            atual = melhor

    unico = max((frozenset([e]) for e in estilos), key=nota)
    return sorted(max((melhorar(unico), melhorar(frozenset(estilos))), key=nota))


def analisar(bruto, estilos=None):
    textos = interpretar(bruto["textos"])
    area_folha = bruto["w"] * bruto["h"]
    if not estilos:
        estilos = escolher_estilos(bruto["linhas"], textos, area_folha)
    faces = _faces(bruto["linhas"], [e for e in estilos if e in bruto["linhas"]])
    por_face = _dentro(faces, textos)

    tam_lotes = [faces[f].area for f, ts in por_face.items() if any(t["tipo"] == "lote" for t in ts)]
    med = statistics.median(tam_lotes) if tam_lotes else area_folha / 400
    itens = []
    for i, face in enumerate(faces):
        ts = por_face.get(i, [])
        nums = [t for t in ts if t["tipo"] == "lote"]
        areas = [t for t in ts if "area" in t]
        rotulos = [t for t in ts if t["tipo"] == "rotulo"]
        item = dict(tipo="ignorar", numero="", quadra="", area="", area_origem="", nome="", aviso="")
        carimbo = any(t["tipo"] == "carimbo" for t in ts)
        if rotulos and med * .2 < face.area < area_folha * .5 and not carimbo:
            item.update(tipo=rotulos[0]["valor"], nome=rotulos[0]["t"])
        elif nums and med * .12 < face.area < med * 12 and not carimbo:
            nums.sort(key=lambda t: (not t["explicito"], -t["size"]))
            item.update(tipo="lote", numero=nums[0]["valor"])
            if len(nums) > 1 and nums[0]["explicito"] == nums[1]["explicito"]:
                item["aviso"] = "Mais de um número dentro deste lote: " + ", ".join(t["valor"] for t in nums)
        elif any(t["tipo"] == "rua" for t in ts) and not carimbo and face.area < area_folha * .6:
            item["tipo"] = "via"
        elif face.area < med * .12:
            continue
        if item["tipo"] not in ("ignorar", "via") and areas:
            item.update(area=areas[0]["area"], area_origem="projeto")
        itens.append((face, item))

    # escala: primeiro pelas áreas escritas, depois pela unidade do DXF, depois pelo carimbo
    razoes = [(valor(it["area"]) / f.area) ** .5 for f, it in itens if it["tipo"] == "lote" and it["area"] and valor(it["area"]) > 0]
    metro, origem = None, None
    if len(razoes) >= 3:
        metro, origem = statistics.median(razoes), "áreas escritas nos lotes"
    elif bruto.get("unidade_m"):
        metro, origem = bruto["unidade_m"], "unidade do DXF"
    elif bruto.get("ponto_mm"):
        escalas = {e for t in textos for e in RE_ESCALA.findall(t["t"])}
        if len(escalas) == 1:
            metro = bruto["ponto_mm"] / 1000 * int(escalas.pop().replace(".", ""))
            origem = "escala escrita na prancha"

    _quadras(itens, [t for t in textos if t["tipo"] == "quadra"], med)
    saida = []
    for i, (f, it) in enumerate(itens):
        calc = f.area * metro ** 2 if metro else None
        it.update(id=i, ext=[[round(x, 2), round(y, 2)] for x, y in f.exterior.coords],
                  furos=[[[round(x, 2), round(y, 2)] for x, y in r.coords] for r in f.interiors],
                  area_calc=round(calc, 2) if calc else None)
        saida.append(it)
    return dict(w=bruto["w"], h=bruto["h"], pagina=bruto["pagina"], paginas=bruto["paginas"],
                metro=metro, escala_origem=origem, faces=saida,
                textos=[dict(id=t["id"], t=t["t"], x=round(t["x"], 2), y=round(t["y"], 2), ang=round(t["ang"], 1),
                             size=round(t["size"], 2), tipo=t["tipo"], valor=t.get("valor"), oculto=False)
                        for t in textos if t["tipo"] in ("medida", "rua", "quadra", "lote")],
                estilos=[dict(nome=e, usado=e in estilos, linhas=len(l)) for e, l in
                         sorted(bruto["linhas"].items(), key=lambda kv: -len(kv[1]))])


def _quadras(itens, rotulos, med):
    """Lotes encostados formam uma quadra; o nome vem do texto mais próximo, sem inventar."""
    lotes = [(f, it) for f, it in itens if it["tipo"] == "lote"]
    if not lotes or not rotulos:
        return
    folga = med ** .5 * .04
    grupos = list(get_parts(unary_union([f.buffer(folga) for f, _ in lotes])))
    pares = sorted((g.distance(Point(t["x"], t["y"])), i, j) for i, g in enumerate(grupos) for j, t in enumerate(rotulos))
    nome, usados = {}, set()
    for d, i, j in pares:
        if i in nome or j in usados or d > med ** .5 * 1.2:
            continue
        nome[i] = rotulos[j]["valor"]
        usados.add(j)
    for f, it in lotes:
        for i, g in enumerate(grupos):
            if i in nome and g.contains(f.representative_point()):
                it["quadra"] = nome[i]


def poligono(face):
    p = Polygon(face["ext"], face["furos"])
    return p if p.is_valid else p.buffer(0)


def centro(p):
    c = maximum_inscribed_circle(p, tolerance=max(p.area ** .5 / 60, .01))
    (x, y), _ = c.coords
    m = p.centroid  # em lote comprido o centro fica melhor que qualquer ponto igualmente largo
    if p.contains(m) and p.boundary.distance(m) > c.length * .8:
        return m.x, m.y, p.boundary.distance(m)
    return x, y, c.length


def conferir(proj):
    """Lista o que a pessoa precisa olhar antes de mostrar o mapa ao cliente."""
    avisos = []
    lotes = [f for f in proj["faces"] if f["tipo"] == "lote"]
    if not lotes:
        return [dict(id=None, texto="Nenhum lote foi reconhecido. Teste outras linhas em “Linhas do projeto” ou toque "
                                    "em cada área do mapa para dizer o que ela é.")]
    vistos = {}
    for f in lotes:
        if f["aviso"]:
            avisos.append(dict(id=f["id"], texto=f["aviso"]))
        if not f["numero"]:
            avisos.append(dict(id=f["id"], texto="Lote sem número"))
            continue
        chave = (f["quadra"], f["numero"].lstrip("0"))
        if chave in vistos:
            onde = f" na quadra {f['quadra']}" if f["quadra"] else " (quadras sem nome)"
            avisos.append(dict(id=f["id"], texto=f"Lote {f['numero']} aparece mais de uma vez{onde}"))
        vistos[chave] = f
        if f["area"] and f["area_calc"]:
            try:
                esc = valor(f["area"])
            except ValueError:
                avisos.append(dict(id=f["id"], texto=f"Área do lote {f['numero']} não é um número: {f['area']}"))
                continue
            if esc and abs(esc - f["area_calc"]) / esc > .05:
                avisos.append(dict(id=f["id"], texto=f"Lote {f['numero']}{' da quadra ' + f['quadra'] if f['quadra'] else ''}: "
                                   f"área escrita {f['area']} m², desenho mede {formatar(f['area_calc'])} m²"))
    por_quadra = {}
    for q, n in vistos:
        if n.isdigit():
            por_quadra.setdefault(q, set()).add(int(n))
    for q, ns in sorted(por_quadra.items()):
        falta = sorted(set(range(min(ns), max(ns) + 1)) - ns)
        if q and falta:
            avisos.append(dict(id=None, texto=f"Quadra {q}: não encontrei o(s) lote(s) {', '.join(map(str, falta[:20]))}"
                               + (f" e mais {len(falta) - 20}" if len(falta) > 20 else "")))
    polis = [poligono(f) for f in lotes]
    arv = STRtree(polis)
    soltos = [t["valor"] for t in proj["textos"] if t["tipo"] == "lote" and not len(arv.query(Point(t["x"], t["y"]), "intersects"))]
    if soltos:
        avisos.append(dict(id=None, texto=f"{len(soltos)} número(s) do projeto ficaram fora dos lotes: "
                           + ", ".join(soltos[:15]) + ("…" if len(soltos) > 15 else "")))
    if not proj["metro"]:
        avisos.append(dict(id=None, texto="Não encontrei a escala, então as áreas que não estão escritas no projeto ficam em branco."))
    return avisos
