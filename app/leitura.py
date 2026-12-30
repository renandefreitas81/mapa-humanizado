"""Lê PDF vetorial ou DXF e devolve linhas (por estilo) e textos, com o eixo y para baixo."""
import math
from collections import defaultdict


class ErroLeitura(Exception):
    """Problema no arquivo que a pessoa consegue entender e resolver."""


def ler(caminho, nome, pagina=None, ocr=None):
    ext = nome.lower().rsplit(".", 1)[-1]
    if ext == "pdf":
        return ler_pdf(caminho, pagina, ocr)
    if ext == "dxf":
        return ler_dxf(caminho)
    if ext == "dwg":
        raise ErroLeitura("DWG ainda não é lido direto. No AutoCAD, salve como DXF ou exporte em PDF e envie de novo.")
    raise ErroLeitura("Envie um arquivo PDF ou DXF.")


def _cor(c):
    if c is None:
        return "preto"
    if isinstance(c, (int, float)):
        c = [c]
    try:
        return "/".join(f"{float(v):.2f}" for v in c)
    except (TypeError, ValueError):
        return str(c)


def _juntar_caracteres(chars, altura):
    """Junta caracteres em textos seguindo a direção da escrita, inclusive em textos girados."""
    textos, atual = [], None

    def fechar():
        if atual and atual["t"].strip():
            a = math.radians(atual["ang"])
            ux, uy = math.cos(a), math.sin(a)
            larg = (atual["fx"] - atual["x0"]) * ux + (atual["fy"] - atual["y0"]) * uy
            s = atual["size"]
            # centro visual: meio da largura e meia altura de maiúscula acima da linha de base
            cx = atual["x0"] + ux * larg / 2 + uy * s * 0.35
            cy = atual["y0"] + uy * larg / 2 - ux * s * 0.35
            textos.append(dict(t=" ".join(atual["t"].split()), x=cx, y=cy, ang=atual["ang"], size=s))

    for c in chars:
        a, b, _, _, e, f = c["matrix"]
        ang = -math.degrees(math.atan2(b, a))
        x, y = e, altura - f
        adv = c.get("adv", 0) * math.hypot(a, b)
        co, si = abs(math.cos(math.radians(ang))), abs(math.sin(math.radians(ang)))
        larg, alt = c["x1"] - c["x0"], c["bottom"] - c["top"]
        size = (alt - adv * si) / co if co > si else (larg - adv * co) / si
        size = max(size, 0.5)
        ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        if atual and abs((ang - atual["ang"] + 180) % 360 - 180) < 2 and abs(size - atual["size"]) < size * 0.25:
            dx, dy = x - atual["fx"], y - atual["fy"]
            avanco, desvio = dx * ux + dy * uy, abs(-dx * uy + dy * ux)
            if desvio < size * 0.25 and -size * 0.4 < avanco < size * 0.9:
                atual["t"] += (" " if avanco > size * 0.18 else "") + c["text"]
                atual["fx"], atual["fy"] = x + ux * adv, y + uy * adv
                continue
        fechar()
        atual = dict(t=c["text"], x0=x, y0=y, fx=x + ux * adv, fy=y + uy * adv, ang=ang, size=size)
    fechar()
    return textos


def ler_pdf(caminho, pagina=None, ocr=None):
    """Qualquer PDF que abre é aceito. Sem linhas de desenho, a análise usa a imagem da página."""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(str(caminho))
    except Exception as e:
        if "assword" in str(e):
            raise ErroLeitura("Este PDF tem senha. Salve uma cópia sem senha e envie de novo.") from e
        raise ErroLeitura("Não consegui abrir este PDF. O arquivo parece estar incompleto ou danificado.") from e
    try:
        total = len(pdf)
        if pagina and not 1 <= pagina <= total:
            raise ErroLeitura(f"Este PDF tem {total} página(s).")
        tam = {i: pdf[i].get_size() for i in range(total)[:300]}
    finally:
        pdf.close()
    vet = None
    try:
        vet = _vetores(caminho, pagina, total)
    except Exception:
        pass  # PDF fora do padrão: segue pela imagem
    if vet:
        n = vet["pagina"]
    else:
        n = pagina or max(tam, key=lambda i: (round(tam[i][0] * tam[i][1]), -i)) + 1
        vet = dict(linhas={}, textos=[], w=tam[n - 1][0], h=tam[n - 1][1])
    return dict(vet, unidade_m=None, ponto_mm=25.4 / 72, pagina=n, paginas=total, caminho=str(caminho), ocr=ocr)


def _vetores(caminho, pagina, total):
    import pdfplumber

    with pdfplumber.open(caminho) as pdf:
        # sem página escolhida, usa a que tem mais desenho entre as primeiras
        indices = [pagina - 1] if pagina else range(min(total, 8))
        pag = max((pdf.pages[i] for i in indices),
                  key=lambda p: len(p.lines) + len(p.curves) + len(p.rects))
        linhas = defaultdict(list)
        for o in [*pag.lines, *pag.curves, *pag.rects]:
            pts = [(float(x), float(y)) for x, y in o.get("pts") or []]
            if o["object_type"] == "rect" and pts:
                pts = pts + pts[:1]
            if len(pts) < 2:
                continue
            if o.get("stroke"):
                estilo = f"cor {_cor(o.get('stroking_color'))} · traço {float(o.get('linewidth') or 0):.2f}"
                if o.get("dash") and o["dash"][0]:
                    estilo += " · tracejado"
            elif o.get("fill"):
                estilo = f"preenchimento {_cor(o.get('non_stroking_color'))}"
                pts = pts if pts[0] == pts[-1] else pts + pts[:1]
            else:
                continue
            linhas[estilo].append(pts)
        if sum(map(len, linhas.values())) < 8 and not pagina:
            return None
        return dict(w=float(pag.width), h=float(pag.height), linhas=dict(linhas),
                    textos=_juntar_caracteres(pag.chars, float(pag.height)), pagina=pag.page_number)


def ler_dxf(caminho):
    from ezdxf import path, recover
    from ezdxf.disassemble import recursive_decompose

    try:
        doc, _ = recover.readfile(caminho)
    except Exception as e:
        raise ErroLeitura("Não consegui abrir este DXF. Tente salvar de novo em uma versão mais antiga, como DXF 2013.") from e
    linhas, textos = defaultdict(list), []
    for ent in recursive_decompose(doc.modelspace()):
        tipo, camada = ent.dxftype(), f"camada {ent.dxf.get('layer', '0')}"
        try:
            if tipo in ("TEXT", "ATTRIB", "MTEXT"):
                if tipo == "MTEXT":
                    t, size, ang = ent.plain_text(), ent.dxf.char_height, ent.get_rotation()
                    p, alinh = ent.dxf.insert, ent.dxf.get("attachment_point", 1)
                    dx, dy = {1: .5, 2: 0, 0: -.5}[alinh % 3], {0: -.5, 1: 0, 2: .5}[(alinh - 1) // 3]
                else:
                    t, size, ang = ent.plain_text(), ent.dxf.height, ent.dxf.get("rotation", 0)
                    al, p1, p2 = ent.get_placement()
                    p, n = p1, al.name
                    dx = 0 if "CENTER" in n or n.startswith("MIDDLE") else -.5 if "RIGHT" in n else .5
                    dy = 0 if "MIDDLE" in n else -.5 if n.startswith("TOP") else .5
                partes = [s.strip() for s in t.split("\n") if s.strip()]
                a = math.radians(ang)
                for i, s in enumerate(partes):
                    larg = len(s) * size * .6
                    ex = dx * larg
                    ey = dy * size * (1 + 1.6 * (len(partes) - 1)) + size * 1.6 * ((len(partes) - 1) / 2 - i)
                    textos.append(dict(t=" ".join(s.split()), x=p.x + ex * math.cos(a) - ey * math.sin(a),
                                       y=p.y + ex * math.sin(a) + ey * math.cos(a), ang=-ang, size=size))
            elif tipo in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE"):
                pts = [(v.x, v.y) for v in path.make_path(ent).flattening(0.05)]
                if len(pts) > 1:
                    linhas[camada].append(pts)
        except Exception:
            continue  # uma entidade defeituosa não impede a leitura do resto
    todos = [p for ls in linhas.values() for l in ls for p in l]
    if len(todos) < 8:
        raise ErroLeitura("Não encontrei o desenho do loteamento neste DXF.")
    x0, x1 = min(p[0] for p in todos), max(p[0] for p in todos)
    y0, y1 = min(p[1] for p in todos), max(p[1] for p in todos)
    k = 1600 / max(x1 - x0, y1 - y0, 1e-9)
    for ls in linhas.values():
        ls[:] = [[((x - x0) * k, (y1 - y) * k) for x, y in l] for l in ls]
    for t in textos:
        t.update(x=(t["x"] - x0) * k, y=(y1 - t["y"]) * k, size=t["size"] * k)
    metro = {4: .001, 5: .01, 6: 1.0}.get(doc.header.get("$INSUNITS", 0))
    return dict(w=(x1 - x0) * k, h=(y1 - y0) * k, linhas=dict(linhas), textos=textos,
                unidade_m=metro / k if metro else None, ponto_mm=None, pagina=1, paginas=1)
