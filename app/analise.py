"""Transforma linhas e textos do projeto em lotes, quadras, áreas e medidas.

Regra principal: número, medida e área escritos no projeto são copiados como estão. O que for
calculado pelo desenho fica marcado como calculado.
"""
import math
import re
import statistics
import unicodedata

from shapely import STRtree, affinity, get_parts, maximum_inscribed_circle, polygonize, unary_union
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import split

from . import imagem, limpa
from .leitura import ErroLeitura

RE_AREA = re.compile(r"(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)\s*m\s*(?:²|2\b)", re.I)
RE_HECTARE = re.compile(r"(\d+(?:[.,]\d+)+)\s*ha\b", re.I)
RE_LOTE = re.compile(r"^(LOTES?|LTS?|L)?[\s.:\-]*(?:N[º°.]\s*)?(\d{1,3}(?:-?[A-Z])?)$")
RE_MEDIDA = re.compile(r"^(?:[RD]\s*=\s*)?\d{1,4}[.,]\d{1,3}\s*m?$", re.I)
RE_QUADRA = re.compile(r"^(QUADRA|QUAD|QDA|QD|Q)(?:[\s.:\-]+([A-Z]{1,2})|[\s.:\-]*(\d{1,3}[A-Z]?))$")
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


def metros(area):
    """Valor em m² de uma área escrita como '500,40' ou '1,6340 ha'."""
    return valor(area[:-2].strip()) * 10000 if area.endswith("ha") else valor(area)


def com_unidade(area):
    return area if area.endswith("ha") else f"{area} m²"


def formatar(v):
    return f"{v:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def interpretar(textos):
    for i, t in enumerate(textos):
        t["id"] = i
        s = limpo(t["t"])
        t["tipo"] = "outro"
        area, hectare = RE_AREA.search(t["t"]), RE_HECTARE.search(t["t"])
        area = area or hectare
        resto = limpo(t["t"].replace(area.group(0), "")).strip(" -–:=/") if area else s
        if area:
            t["area"] = area.group(1) + (" ha" if area is hectare else "")
            resto = re.sub(r"\s*\b(AREA|A)\s*[:=]?\s*$", "", resto).strip(" -–:=/")
            t["tipo"] = "area"
        lote = RE_LOTE.match(resto)
        quadra = RE_QUADRA.match(s)
        if quadra:
            t.update(tipo="quadra", valor=quadra.group(2) or quadra.group(3))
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


def _avaliar(faces, textos, area_folha, usar_area=False):
    """Boa combinação de linhas: muitos lotes com um número só, inteiros, com pouco picotado."""
    por_face = _dentro(faces, [t for t in textos if t["tipo"] in ("lote", "rotulo")])
    lotes = [faces[f].area for f, ts in por_face.items() if sum(t["tipo"] == "lote" for t in ts) == 1]
    if usar_area:  # na imagem, o melhor recorte deixa número e metragem juntos, um de cada, na mesma área
        nota, total = 0, 0
        for f, ts in _dentro(faces, textos).items():
            n, a = sum(t["tipo"] == "lote" for t in ts), sum("area" in t for t in ts)
            if faces[f].area < area_folha * .1 and (n == 1 or a == 1) and n < 3 and a < 2:
                nota += (n == 1) + (a == 1) + (n == 1 and a == 1)
                total += faces[f].area
        return (round(nota * total), nota, sum(area_folha * 1e-4 < f.area < area_folha * .03 for f in faces))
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


def _contar(proj):
    return sum(f["tipo"] == "lote" for f in proj["faces"])


def analisar(bruto, estilos=None):
    """Tenta o desenho vetorial; se não achar lotes, lê a página como imagem. Nunca recusa um PDF que abriu."""
    por_imagem = bool(estilos and set(estilos) <= {*imagem.VARIANTES, *limpa.VARIANTES})
    proj = None
    if bruto["linhas"] and not por_imagem:
        # letras convertidas em desenho não aparecem como texto: usa o OCR guardado, se houver
        textos = bruto["textos"] + _texto_ocr(bruto) if isinstance(bruto.get("ocr"), list) else bruto["textos"]
        proj = _montar(bruto, textos, estilos, None)
        proj["ocr"] = bruto.get("ocr")
        if estilos or not bruto.get("caminho") or _contar(proj) >= 3:
            return proj
    if not bruto.get("caminho"):
        raise ErroLeitura("Não encontrei o desenho do loteamento neste arquivo.")
    if not isinstance(bruto.get("ocr"), list):
        nativo = imagem.tamanho_nativo(bruto["caminho"], bruto["pagina"]) or 0
        rgb, k = imagem.desenhar_pagina(bruto["caminho"], bruto["pagina"], min(max(nativo, 5000), 7600))
        if limpa.eh_limpa(rgb):
            colorido = _analisar_limpa(bruto, rgb, k, estilos)
            if colorido:
                return colorido
        bruto["ocr"] = None
    rgb, k = imagem.desenhar_pagina(bruto["caminho"], bruto["pagina"])
    letras = None
    if not bruto.get("ocr"):
        lidos, letras = imagem.ler_textos(rgb)
        bruto["ocr"] = _em_pontos(lidos, k)
    if proj:
        com_ocr = _montar(bruto, bruto["textos"] + _texto_ocr(bruto), None, None)
        com_ocr["ocr"] = bruto["ocr"]
        if _contar(com_ocr) >= 3:
            return com_ocr
    nomes = [e for e in estilos or imagem.VARIANTES if e in imagem.VARIANTES]
    textos = interpretar(bruto["textos"] + _texto_ocr(bruto))
    area_folha = bruto["w"] * bruto["h"]
    opcoes = {n: [imagem.para_pagina(p, k) for p in imagem.regioes(rgb, n)] for n in nomes}  # um por vez, para poupar memória
    usado = max(nomes, key=lambda n: _avaliar(opcoes[n], textos, area_folha, True))
    faces = _combinar(opcoes, usado, textos, area_folha) if len(nomes) > 1 else opcoes[usado]
    if letras is not None:
        lotes = imagem.do_tamanho_de_lote(faces, textos)
        novos = _em_pontos(imagem.ler_dentro(letras, [affinity.scale(p, k, k, origin=(0, 0)) for p in lotes]), k)
        dentro = STRtree(lotes) if lotes else None
        # dentro dos lotes a segunda leitura complementa a primeira, sem duplicar
        juntos = imagem._sem_repetir([dict(t, conf=t["conf"] + 5) for t in novos if _util(t)] +
                                     [t for t in bruto["ocr"] if dentro is not None and _util(t)
                                      and len(dentro.query(Point(t["x"], t["y"]), "within"))])
        fora = [t for t in bruto["ocr"] if dentro is None or not len(dentro.query(Point(t["x"], t["y"]), "within"))]
        bruto["ocr"] = juntos + fora
    proj = _montar(bruto, bruto["textos"] + _texto_ocr(bruto), [usado], faces)
    proj["ocr"] = bruto["ocr"]
    return proj


def _analisar_limpa(bruto, rgb, k, estilos):
    """Imagem limpa saída do CAD: separa por cor, confere cada metragem com o desenho e copia as cotas."""
    escala = max(rgb.shape) / 7000
    cam = limpa.camadas(rgb)
    guardado = bruto.get("ocr") or dict(tipo="limpa", deitados=limpa.textos_deitados(rgb, cam), circulos=limpa.numeros_em_circulo(rgb, cam, escala))
    deitados = _texto_ocr(dict(ocr=guardado["deitados"]))
    circulos = guardado["circulos"]
    textos = interpretar(bruto["textos"] + deitados)
    if len(circulos) >= 4:  # o número está no círculo: algarismo solto em outro lugar não é lote
        textos = [t for t in textos if t["tipo"] != "lote"] + interpretar([dict(c, t=c["t"] or "?") for c in circulos])
    if sum(t["tipo"] in ("lote", "area") for t in textos) < 4:
        return None
    em_px = [dict(t) for t in textos]
    folha = rgb.shape[0] * rgb.shape[1]
    nomes = [e for e in estilos or limpa.VARIANTES if e in limpa.VARIANTES] or list(limpa.VARIANTES)
    opcoes, largas, guarda = {}, [], {}
    for n in nomes:
        retos = limpa.tracos(cam, n, escala)
        guarda[n] = retos
        opcoes.update({(n, f): limpa.regioes(retos, escala, f) for f in (5, 15)})
        largas += limpa.regioes(retos, escala, 31)  # contorno com falha grande: só para reserva, APP e afins
    usado = max(opcoes, key=lambda o: _avaliar(opcoes[o], em_px, folha, True))
    faces = _combinar(opcoes, usado, em_px, folha)

    por_face = _dentro(faces, em_px)
    lotes = [f for f, ts in por_face.items() if any(t["tipo"] in ("lote", "area") for t in ts) and faces[f].area < folha * .05]
    if len(lotes) < 3:
        return None
    med = statistics.median(faces[f].area for f in lotes)
    com_num = {f for f in lotes if any(t["tipo"] == "lote" for t in por_face[f])}
    lotes = [f for f in (com_num if len(circulos) >= 4 else lotes) if med * .2 < faces[f].area < med * 5]
    razoes = [metros(t["area"]) / faces[f].area for f in lotes for t in por_face[f] if "area" in t and metros(t["area"]) > 0]
    m2 = statistics.median(razoes) if len(razoes) >= 3 else None

    # áreas grandes com nome (reserva, APP): procura em todas as cores a que fecha em volta do nome
    grupo = unary_union([faces[f] for f in lotes])
    extras = []
    for t in em_px:
        if t["tipo"] != "rotulo":
            continue
        p = Point(t["x"], t["y"])
        escrita = min((o for o in em_px if "area" in o and abs(o["x"] - t["x"]) < 160 * escala and 0 < o["y"] - t["y"] < 90 * escala),
                      key=lambda o: o["y"] - t["y"], default=None)
        alvo = metros(escrita["area"]) / m2 if escrita and m2 else None
        cand = [f for fs in [*opcoes.values(), largas] for f in fs if med * 1.5 < f.area < folha * .3 and f.contains(p)
                and f.distance(grupo) < med ** .5 * 4 and f.intersection(grupo).area < med * .3]
        if cand:
            f = min(cand, key=lambda f: abs(f.area / alvo - 1)) if alvo else min(cand, key=lambda f: f.area)
            if not alvo or abs(f.area / alvo - 1) < .12:
                faces = [g for g in faces if not g.contains(p) and g.intersection(f).area < g.area * .5]
                extras.append(f)
                t["achado"] = True
    faces += extras
    em_px = [t for t in em_px if t["tipo"] != "rotulo" or t.get("achado")]  # o resto é legenda ou carimbo

    # metragem: várias leituras, e vale a que o desenho confirma
    por_face = _dentro(faces, em_px)
    lotes = [f for f, ts in por_face.items() if faces[f].area < med * 5 and any(t["tipo"] in ("lote", "area") for t in ts)]
    lidas = limpa.metragens(rgb, cam, [faces[f] for f in lotes], escala)
    tirar, novos = set(), []

    def eleger(f, ls, tol):
        votos = {}
        for t in ls:
            for v in re.findall(r"\d{1,3}(?:\.\d{3})*,\d\d|\d{4,6}", t["t"].replace(" ", "")):
                v = v if "," in v else v[:-2] + "," + v[-2:]
                if not m2 or abs(valor(v) / (faces[f].area * m2) - 1) < tol:
                    votos[v] = votos.get(v, 0) + 1
        return votos

    eleitas = {f: eleger(f, [*ls, *(t for t in por_face[f] if "area" in t)], .035) for f, ls in zip(lotes, lidas)}
    falta = [f for f in lotes if not eleitas[f]]
    if falta and m2:
        for f, ls in zip(falta, limpa.metragens(rgb, cam, [faces[f] for f in falta], escala, 45 * escala)):
            de_outros = {v for g, vs in eleitas.items() if g != f for v in vs}
            eleitas[f] = {v: n for v, n in eleger(f, ls, .06).items() if v not in de_outros}
    primeira = {f for f in lotes if f not in falta}
    for f, votos in eleitas.items():
        tirar |= {t["id"] for t in por_face[f] if "area" in t}
        if votos:
            v = max(votos, key=votos.get)
            c = faces[f].representative_point()
            novos.append(dict(t=f"{v} m²", x=c.x, y=c.y, ang=0, size=14 * escala, larg=80 * escala, conf=95 if votos[v] > 1 and f in primeira else 60))
    em_px = [t for t in em_px if not (t["tipo"] == "area" and t["id"] in tirar)] + novos
    divisas = [faces[f] for f in lotes]
    cotas = limpa.cotas_desenhadas(rgb, cam, guarda[usado[0]], divisas, escala)

    final = [{c: v for c, v in t.items() if c in ("t", "x", "y", "ang", "size", "larg", "conf", "circulo")} for t in em_px]
    proj = _montar(bruto, [dict(t, x=t["x"] / k, y=t["y"] / k, size=t["size"] / k) for t in final if t["t"] != "?"],
                   [usado[0]], [imagem.para_pagina(p, k) for p in faces], len(circulos) >= 4)
    base = 1 + max((t["id"] for t in proj["textos"]), default=0) + len(final)
    for i, c in enumerate(cotas):
        d = "".join("M" + "L".join(f"{x / k:.3f},{y / k:.3f}" for x, y in tr) + "Z" for tr in c["tracos"])
        proj["textos"].append(dict(id=base + i, t="", x=round(c["x"] / k, 2), y=round(c["y"] / k, 2), ang=round(c["ang"], 1),
                                   size=round(c["size"] / k, 2), tipo="medida", valor=None, oculto=False, duvida=False, desenho=d))
    proj["estilos"] = [dict(nome=e, usado=e == usado[0], linhas=None) for e in limpa.VARIANTES]
    proj["sugestao"] = _cabecalho(deitados, lambda t: limpa.ler_linha(rgb, t["x"], t["y"], t["larg"] * 1.7, t["size"]))
    proj["ocr"] = guardado
    nums = [f["numero"] for f in proj["faces"] if f["tipo"] == "lote" and f["numero"]]
    proj["numerado"] = len(set(nums)) > len(nums) * .9  # numeração única no projeto todo: não há quadras a cobrar
    return proj


def _cabecalho(textos, reler):
    """Nome e lugar do empreendimento, quando estão escritos no carimbo."""
    exp = re.compile(r"(CONDOM[IÍ]NIO|LOTEAMENTO|RESIDENCIAL|CH[AÁ]CARAS|PARQUE RESIDENCIAL)\s+\w.*")
    nomes = [t for t in textos if exp.match(t["t"].upper()) and t["conf"] > 50]
    nome = ""
    if nomes:
        t = max(nomes, key=lambda t: len(t["t"]))
        inteiro = exp.search(reler(t).upper())
        nome = inteiro.group(0) if inteiro and len(inteiro.group(0)) >= len(t["t"]) else t["t"]
    lugar = [t["t"] for t in textos if re.search(r"[-/–]\s*[A-Z]{2}$", t["t"]) and len(t["t"]) > 8 and t["conf"] > 50]
    return dict(titulo=nome.strip(" |_-.")[:80], local=max(lugar, key=len, default="")[:80])


def _combinar(opcoes, usado, textos, area_folha):
    """Usa o melhor corte de tinta e conserta, com os outros, o lugar onde uma divisa sumiu ou sobrou."""
    def notas(faces):
        saida = {}
        for f, ts in _dentro(faces, textos).items():
            n, a = sum(t["tipo"] == "lote" for t in ts), sum("area" in t for t in ts)
            if (n == 1 or a == 1) and n < 3 and a < 2 and faces[f].area < area_folha * .1:
                saida[f] = (n == 1) + (a == 1)
        return saida

    faces = list(opcoes[usado])
    boas = notas(faces)
    if len(boas) < 4:
        return faces
    med = statistics.median(faces[f].area for f, n in boas.items() if n == max(boas.values()))
    for nome, outras in opcoes.items():
        if nome == usado:
            continue
        lote = [(outras[f], n) for f, n in notas(outras).items() if med * .6 < outras[f].area < med * 1.5]
        if not lote:
            continue
        arv = STRtree([p for p, _ in lote])
        # divisa que sumiu: uma área grande vira os lotes que o outro corte enxergou dentro dela
        nova = []
        for f in faces:
            if med * 1.6 < f.area < med * 60:
                partes = [lote[i][0] for i in arv.query(f, "intersects") if lote[i][0].intersection(f).area > lote[i][0].area * .92]
                if len(partes) > 1 and sum(p.area for p in partes) > f.area * .85:
                    nova += partes
                    continue
            nova.append(f)
        faces = nova
        # traço que sobrou: pedaços pequenos dão lugar ao lote inteiro
        arv = STRtree(faces)
        fora, entra = set(), []
        for p, n in lote:
            dentro = [int(i) for i in arv.query(p, "intersects") if faces[i].intersection(p).area > faces[i].area * .9]
            if n == 2 and len(dentro) > 1 and not fora & set(dentro) and sum(faces[i].area for i in dentro) > p.area * .85 \
                    and p.area > med * .85 and max(faces[i].area for i in dentro) < med * .8:
                fora |= set(dentro)
                entra.append(p)
        faces = [f for i, f in enumerate(faces) if i not in fora] + entra
        # lote que só fechou no outro corte: no melhor, ele vazou para o fundo da folha
        arv = STRtree(faces)
        faces += [p for p, n in lote if n == 2 and sum(faces[i].intersection(p).area for i in arv.query(p, "intersects")
                                                       if faces[i].area < med * 5) < p.area * .08]
    return faces


def _em_pontos(textos, k):
    return [dict(t, x=t["x"] / k, y=t["y"] / k, size=t["size"] / k, larg=t["larg"] / k) for t in textos]


def _util(t):
    return interpretar([dict(t)])[0]["tipo"] != "outro"


def _texto_ocr(bruto):
    """Textos do OCR com os tropeços mais comuns arrumados: 'm²' lido errado e ponto no lugar da vírgula."""
    saida = []
    for t in bruto["ocr"]:
        if t["conf"] < (55 if re.fullmatch(r"\W*\w{1,3}\W*", t["t"]) else 40):
            continue
        s = t["t"].strip(" |_'\"`~-–—[](){}“”‘’«»*•=;:")
        s = re.sub(r"(\d)\.(\d\d)(?=\D|$)", r"\1,\2", s)
        s = re.sub(r"(\d[\d.,]*\d)\s*[mn][^\s\w.,]?[2²?*°ºª'\"!zZ]?$", lambda m: m.group(0) if m.group(0).endswith("m") else m.group(1) + " m²", s)
        # número com decimais acima de 100 dentro de lote é metragem, não lado
        m = re.fullmatch(r"(\d{3,4},\d\d|\d{1,2}\.\d{3},\d\d)\s*m?", s)
        saida.append(dict(t, t=m.group(1) + " m²" if m else s))
    nums = [t["size"] for t in saida if RE_LOTE.match(limpo(t["t"]))]
    curtos = [limpo(t["t"]) for t in saida if re.fullmatch(r"\d{1,2}", limpo(t["t"]))]
    if sum(c[0] == "0" and len(c) == 2 for c in curtos) >= 3:  # projeto escreve 01, 02...: dígito solto é sobra
        saida = [t for t in saida if not re.fullmatch(r"\d|00", limpo(t["t"]))]
    if len(nums) > 5:  # sobras de outros textos são bem menores que os números dos lotes
        corte = statistics.quantiles(nums, n=10)[6] * .62
        saida = [t for t in saida if t["size"] >= corte or not re.fullmatch(r"\d{1,3}[A-Z]?", limpo(t["t"]))]
    return saida


def _folha(face, bruto):
    """O fundo da prancha, dentro da moldura, não é rua."""
    x0, y0, x1, y1 = face.bounds
    return x1 - x0 > bruto["w"] * .8 and y1 - y0 > bruto["h"] * .75


def _montar(bruto, textos, estilos, faces, numerado=False):
    textos = interpretar(textos)
    for t in textos:  # nome de quadra com duas letras, no OCR, quase sempre é leitura errada
        if t["tipo"] == "quadra" and "conf" in t and re.fullmatch("[A-Z]{2}", t["valor"]):
            t["tipo"] = "outro"
    lidas = [t for t in textos if t["tipo"] == "medida" and "conf" in t]
    for t in lidas:  # a altura medida na imagem oscila; todas saem do mesmo tamanho
        t["size"] = statistics.median(m["size"] for m in lidas) if t is lidas[0] else lidas[0]["size"]
    raster = faces is not None
    area_folha = bruto["w"] * bruto["h"]
    if not raster:
        if not estilos:
            estilos = escolher_estilos(bruto["linhas"], textos, area_folha)
        faces = _faces(bruto["linhas"], [e for e in estilos if e in bruto["linhas"]])
    por_face = _dentro(faces, textos)

    tam_lotes = [faces[f].area for f, ts in por_face.items() if any(t["tipo"] == "lote" for t in ts)]
    med = statistics.median(tam_lotes) if tam_lotes else area_folha / 400
    angs = [t["ang"] for f, ts in por_face.items() for t in ts if t["tipo"] == "lote"]
    sentido = max(angs, key=lambda a: sum(abs(a - b) < 15 for b in angs)) if angs else 0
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
        elif (nums or numerado and areas) and med * .12 < face.area < med * 12 and not carimbo:
            if nums and "conf" in nums[0] and not numerado:  # pedaço de medida lido como número: fica fora do sentido ou do tamanho dos demais
                certos = [t for t in nums if t["explicito"] or (abs(t["ang"] - sentido) < 25 and t["size"] > max(n["size"] for n in nums) * .62)]
                nums = certos or nums
                nums[0]["conf"] = nums[0].get("conf", 100) if certos else 0
            nums.sort(key=lambda t: (not t["explicito"], -t["size"]))
            nums = nums or [dict(valor="", explicito=True)]
            item.update(tipo="lote", numero=nums[0]["valor"])
            if nums[0].get("conf", 100) < 80:
                item["aviso"] = f"Lote {nums[0]['valor']}: número lido com dúvida, confira"
            if len(nums) > 1 and nums[0]["explicito"] == nums[1]["explicito"]:
                item["aviso"] = "Mais de um número dentro deste lote: " + ", ".join(t["valor"] for t in nums)
        elif any(t["tipo"] == "rua" for t in ts) and not carimbo and not _folha(face, bruto) and face.area < area_folha * .6:
            item["tipo"] = "via"
        elif face.area < med * .12:
            continue
        if item["tipo"] not in ("ignorar", "via") and areas:
            item.update(area=areas[0]["area"], area_origem="projeto")
            if item["tipo"] == "lote" and areas[0].get("conf", 100) < 70 and not item["aviso"]:
                item["aviso"] = f"Lote {item['numero'] or 'sem número'}: área lida com dúvida ({com_unidade(item['area'])}), confira no original"
        itens.append((face, item))

    if any("conf" in t for t in textos) and not numerado:
        _completar(itens, med)

    # escala: primeiro pelas áreas escritas, depois pela unidade do DXF, depois pelo carimbo
    razoes = [(metros(it["area"]) / f.area) ** .5 for f, it in itens if it["tipo"] == "lote" and it["area"] and metros(it["area"]) > 0]
    metro, origem = None, None
    if len(razoes) >= 3:
        metro, origem = statistics.median(razoes), "áreas escritas nos lotes"
    elif bruto.get("unidade_m"):
        metro, origem = bruto["unidade_m"], "unidade do DXF"
    elif bruto.get("ponto_mm") and not raster:
        escalas = {e for t in textos for e in RE_ESCALA.findall(t["t"])}
        if len(escalas) == 1:
            metro = bruto["ponto_mm"] / 1000 * int(escalas.pop().replace(".", ""))
            origem = "escala escrita na prancha"

    if metro and any("conf" in t for t in textos):
        for f, it in itens:  # metragem lida pela metade ou de outro lote não entra no mapa
            if it["tipo"] == "lote" and it["area"] and abs(metros(it["area"]) / (f.area * metro ** 2) - 1) > .3:
                it.update(aviso=f"Lote {it['numero'] or 'sem número'}: a área lida ({com_unidade(it['area'])}) não bate com o desenho", area="", area_origem="")

    _quadras(itens, [t for t in textos if t["tipo"] == "quadra"], med)
    saida = []
    for i, (f, it) in enumerate(itens):
        calc = f.area * metro ** 2 if metro else None
        it.update(id=i, ext=[[round(x, 2), round(y, 2)] for x, y in f.exterior.coords],
                  furos=[[[round(x, 2), round(y, 2)] for x, y in r.coords] for r in f.interiors],
                  area_calc=round(calc, 2) if calc else None)
        saida.append(it)
    if any("conf" in t for t in textos):
        _duvidar(textos, [f for f, it in itens if it["tipo"] == "lote"], metro)
    if raster:
        lista = [dict(nome=e, usado=e in estilos, linhas=None) for e in imagem.VARIANTES]
    else:
        lista = [dict(nome=e, usado=e in estilos, linhas=len(l)) for e, l in
                 sorted(bruto["linhas"].items(), key=lambda kv: -len(kv[1]))]
    return dict(w=bruto["w"], h=bruto["h"], pagina=bruto["pagina"], paginas=bruto["paginas"],
                metro=metro, escala_origem=origem, faces=saida,
                textos=[dict(id=t["id"], t=t["t"], x=round(t["x"], 2), y=round(t["y"], 2), ang=round(t["ang"], 1),
                             size=round(t["size"], 2), tipo=t["tipo"], valor=t.get("valor"), oculto=t.get("duvida", False),
                             duvida=t.get("duvida", False))
                        for t in textos if t["tipo"] in ("medida", "rua", "quadra", "lote")],
                estilos=lista, digitalizado=any("conf" in t for t in textos))


def _completar(itens, med):
    """Área do tamanho de um lote, encostada em lotes, mas sem número lido: entra como lote para a pessoa numerar."""
    lotes = [f for f, it in itens if it["tipo"] == "lote"]
    if len(lotes) < 4:
        return
    arv = STRtree(lotes)
    for f, it in itens:
        if it["tipo"] != "ignorar" or not med * .5 < f.area < med * 2 or f.area < f.minimum_rotated_rectangle.area * .75:
            continue
        b = f.buffer(med ** .5 * .04)
        if sum(b.intersection(lotes[i]).area / med ** .5 / (med ** .5 * .04) > .3 for i in arv.query(b, "intersects")):
            it["tipo"] = "lote"


def vizinhos(proj, fid):
    """Lotes ligados a este por divisas: a quadra física."""
    lotes = [f for f in proj["faces"] if f["tipo"] == "lote"]
    polis = [poligono(f) for f in lotes]
    folga = statistics.median(p.area for p in polis) ** .5 * .04
    alvo = poligono(proj["faces"][fid]).representative_point()
    for g in get_parts(unary_union([p.buffer(folga) for p in polis])):
        if g.contains(alvo):
            return [f for f, p in zip(lotes, polis) if g.contains(p.representative_point())]
    return []


def dividir(proj, fid):
    """Corta a área ao meio no sentido do comprimento, para quando a divisa não foi vista."""
    f = proj["faces"][fid]
    p = poligono(f)
    c = list(p.minimum_rotated_rectangle.exterior.coords)[:4]
    if math.dist(c[0], c[1]) < math.dist(c[1], c[2]):
        c = c[1:] + c[:1]
    a, b = [((c[i][0] + c[j][0]) / 2, (c[i][1] + c[j][1]) / 2) for i, j in ((0, 1), (3, 2))]
    a, b = (2 * a[0] - b[0], 2 * a[1] - b[1]), (2 * b[0] - a[0], 2 * b[1] - a[1])
    partes = [g for g in get_parts(split(p, LineString([a, b]))) if g.area > p.area * .05]
    if len(partes) != 2:
        raise ErroLeitura("Não consegui dividir esta área.")
    # a posição do corte é estimada, então as partes não recebem área calculada
    novo = dict(f, id=len(proj["faces"]))
    proj["faces"].append(novo)
    for d, g in zip((f, novo), partes):
        d.update(ext=[[round(x, 2), round(y, 2)] for x, y in g.exterior.coords],
                 furos=[[[round(x, 2), round(y, 2)] for x, y in r.coords] for r in g.interiors],
                 numero="", area="", area_origem="", area_calc=None, aviso="Área dividida ao meio na tela: informe número e área")


def juntar(proj, fid, outra):
    """Une duas áreas encostadas que uma linha do projeto separou por engano."""
    a, b = proj["faces"][fid], proj["faces"][outra]
    pa, pb = poligono(a), poligono(b)
    folga = min(pa.area, pb.area) ** .5 * .05
    novo = unary_union([pa.buffer(folga, join_style="mitre"), pb.buffer(folga, join_style="mitre")]).buffer(-folga, join_style="mitre")
    if fid == outra or novo.geom_type != "Polygon":
        raise ErroLeitura("Essas áreas não estão encostadas.")
    novo = novo.simplify(folga * .1)
    a.update(ext=[[round(x, 2), round(y, 2)] for x, y in novo.exterior.coords],
             furos=[[[round(x, 2), round(y, 2)] for x, y in r.coords] for r in novo.interiors],
             area_calc=round(novo.area * proj["metro"] ** 2, 2) if proj["metro"] else None)
    for c in ("numero", "quadra", "area", "nome"):
        a[c] = a[c] or b[c]
    if a["tipo"] == "ignorar":
        a["tipo"] = b["tipo"]
    b.update(tipo="juntada", numero="", quadra="", area="", nome="", aviso="")


def _duvidar(textos, lotes, metro):
    """Medida lida por OCR só aparece se a leitura foi segura e, havendo escala, se bate com um lado de lote próximo."""
    arv = STRtree(lotes) if lotes else None
    ref = statistics.median(f.area for f in lotes) ** .5 if lotes else 0
    lados = {}
    for t in textos:
        if t["tipo"] != "medida" or "conf" not in t:
            continue
        t["duvida"] = t["conf"] < 60
        if not arv or not metro:
            continue
        v, perto = valor(re.sub(r"[^\d.,]", "", t["t"])), arv.query(Point(t["x"], t["y"]).buffer(ref * .25), "intersects")
        certo = False
        for i in perto:
            if i not in lados:
                c = list(lotes[i].simplify(ref * .03).exterior.coords)
                r = list(lotes[i].minimum_rotated_rectangle.exterior.coords)
                lados[i] = [math.dist(a, b) * metro for l in (c, r) for a, b in zip(l, l[1:])]
            certo |= any(abs(v - m) <= max(m * .06, .4) for m in lados[i])
        t["duvida"] = not certo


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
    if proj.get("digitalizado"):
        avisos.append(dict(id=None, texto="Os números e áreas desta planta foram lidos da imagem e podem ter erro. "
                                          "Compare todos com o original antes de divulgar."))
        n = sum(1 for t in proj["textos"] if t.get("duvida") and t["oculto"])
        if n:
            avisos.append(dict(id=None, texto=f"{n} medida(s) lidas com dúvida estão escondidas. Toque nelas no mapa para conferir."))
        if any(t.get("desenho") for t in proj["textos"]):
            avisos.append(dict(id=None, texto="As medidas foram copiadas do desenho original. Confira se falta alguma."))
        if lotes and not any(t["tipo"] == "medida" for t in proj["textos"]):
            avisos.append(dict(id=None, texto="Não consegui ler as medidas dos lotes nesta imagem."))
    if not lotes:
        return avisos + [dict(id=None, texto="Nenhum lote foi reconhecido. Teste outras linhas em “Linhas do projeto” ou toque "
                                    "em cada área do mapa para dizer o que ela é.")]
    vistos = {}
    for f in lotes:
        if f["aviso"]:
            avisos.append(dict(id=f["id"], texto=f["aviso"]))
        if not f["area"] and proj.get("digitalizado") and f["numero"]:
            avisos.append(dict(id=f["id"], texto=f"Lote {f['numero']}: não consegui ler a área; o mapa mostra a calculada pelo desenho"))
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
                esc = metros(f["area"])
            except ValueError:
                avisos.append(dict(id=f["id"], texto=f"Área do lote {f['numero']} não é um número: {f['area']}"))
                continue
            if esc and abs(esc - f["area_calc"]) / esc > .05:
                avisos.append(dict(id=f["id"], texto=f"Lote {f['numero']}{' da quadra ' + f['quadra'] if f['quadra'] else ''}: "
                                   f"área escrita {com_unidade(f['area'])}, desenho mede {formatar(f['area_calc'])} m²"))
    por_quadra = {}
    for q, n in vistos:
        if n.isdigit():
            por_quadra.setdefault(q, set()).add(int(n))
    for q, ns in sorted(por_quadra.items()):
        falta = sorted(set(range(min(ns), max(ns) + 1)) - ns)
        if falta and (q or proj.get("numerado")):
            avisos.append(dict(id=None, texto=(f"Quadra {q}: n" if q else "N") + f"ão encontrei o(s) lote(s) {', '.join(map(str, falta[:20]))}"
                               + (f" e mais {len(falta) - 20}" if len(falta) > 20 else "")))
    polis = [poligono(f) for f in lotes]
    if proj.get("digitalizado"):
        folga = statistics.median(p.area for p in polis) ** .5 * .04
        for g in get_parts(unary_union([p.buffer(folga) for p in polis])):
            q = [f for f, p in zip(lotes, polis) if g.contains(p.representative_point())]
            ns = {int(f["numero"]) for f in q if f["numero"].isdigit()}
            if len(ns) > 3 and min(ns) <= 2:  # numeração recomeça na quadra: número alto demais é suspeito
                for f in q:
                    if f["numero"].isdigit() and int(f["numero"]) > len(q) * 1.25 + 1:
                        avisos.append(dict(id=f["id"], texto=f"Lote {f['numero']}: número fora da sequência, a quadra tem {len(q)} lotes"))
    arv = STRtree(polis)
    soltos = [t["valor"] for t in proj["textos"] if t["tipo"] == "lote" and not len(arv.query(Point(t["x"], t["y"]), "intersects"))]
    if soltos:
        avisos.append(dict(id=None, texto=f"{len(soltos)} número(s) do projeto ficaram fora dos lotes: "
                           + ", ".join(soltos[:15]) + ("…" if len(soltos) > 15 else "")))
    sem = sum(1 for f in lotes if not f["quadra"])
    if sem and not proj.get("numerado") and proj.get("digitalizado"):
        avisos.append(dict(id=None, texto=f"{sem} lote(s) sem quadra. Toque em um lote, escreva a quadra e marque “todos os lotes encostados”."))
    if not proj["metro"]:
        avisos.append(dict(id=None, texto="Não encontrei a escala, então as áreas que não estão escritas no projeto ficam em branco."))
    return avisos
