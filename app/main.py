"""Servidor do Mapa Humanizado."""
import json
import os
import re
import secrets
import logging
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from shapely.geometry import Point

from . import desenho
from .analise import analisar, conferir, dividir, juntar, poligono, vizinhos
from .leitura import ErroLeitura, ler
from .imagem import desenhar_pagina

DADOS = Path(os.environ.get("PASTA_DADOS", "dados"))
SENHA = os.environ.get("SENHA_ACESSO", "")
LIMITE = 40 * 1024 * 1024
em_leitura: set[str] = set()
trava = threading.Lock()
leitura_unica = threading.Semaphore(1)  # OCR ocupa bastante memória
basico = HTTPBasic(auto_error=False)


def acesso(cred: HTTPBasicCredentials | None = Depends(basico)):
    if SENHA and not (cred and secrets.compare_digest(cred.password.encode(), SENHA.encode())):
        raise HTTPException(401, "Informe a senha de acesso.", {"WWW-Authenticate": 'Basic realm="Mapa Humanizado"'})


app = FastAPI(title="Mapa Humanizado", docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(ErroLeitura)
def erro_leitura(_: Request, e: ErroLeitura):
    return JSONResponse({"detail": str(e)}, 422)


def pasta(pid):
    if not re.fullmatch(r"[0-9a-f]{32}", pid) or not (DADOS / pid / "projeto.json").exists():
        raise HTTPException(404, "Projeto não encontrado.")
    return DADOS / pid


def abrir(pid):
    return json.loads((pasta(pid) / "projeto.json").read_text("utf-8"))


def gravar(pid, proj):
    tmp = DADOS / pid / "projeto.tmp"
    tmp.write_text(json.dumps(proj, ensure_ascii=False), "utf-8")
    tmp.replace(DADOS / pid / "projeto.json")


def resposta(pid, proj):
    return dict(id=pid, arquivo=proj["arquivo"], pagina=proj["pagina"], paginas=proj["paginas"], config=proj["config"],
                escala_origem=proj["escala_origem"], estilos=proj["estilos"], digitalizado=proj.get("digitalizado", False),
                tem_original=(DADOS / pid / "original.pdf").exists(), resumo=desenho.resumo(proj), avisos=conferir(proj),
                faces=[{c: f[c] for c in ("id", "tipo", "numero", "quadra", "area", "area_calc", "nome")} for f in proj["faces"]],
                textos=[{**{c: v for c, v in t.items() if c != "desenho"}, "copiada": bool(t.get("desenho"))} for t in proj["textos"] if t["tipo"] in ("medida", "rua")])


@app.get("/saude")
def saude():
    return {"ok": True}


@app.get("/", dependencies=[Depends(acesso)])
def inicio():
    return FileResponse(Path(__file__).parent / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.post("/api/projetos", dependencies=[Depends(acesso)])
def criar(arquivo: UploadFile = File(), pagina: int | None = Form(None)):
    conteudo = arquivo.file.read(LIMITE + 1)
    if len(conteudo) > LIMITE:
        raise HTTPException(413, "O arquivo passa de 40 MB. Exporte só a prancha do loteamento.")
    nome = os.path.basename(arquivo.filename or "projeto.pdf")[:120]
    ext = nome.lower().rsplit(".", 1)[-1]
    if ext not in ("pdf", "dxf", "dwg"):
        raise ErroLeitura("Envie um arquivo PDF ou DXF.")
    if ext == "dwg":
        raise ErroLeitura("DWG ainda não é lido direto. No AutoCAD, salve como DXF ou exporte em PDF e envie de novo.")
    pid = uuid.uuid4().hex
    (DADOS / pid).mkdir(parents=True)
    original = DADOS / pid / f"original.{ext}"
    original.write_bytes(conteudo)
    em_leitura.add(pid)
    threading.Thread(target=processar, args=(pid, original, nome, pagina), daemon=True).start()
    return dict(id=pid, lendo=True)


def processar(pid, original, nome, pagina):
    """A leitura de uma planta em imagem leva minutos: roda à parte e o celular só pergunta se terminou."""
    try:
        with leitura_unica:
            proj = analisar(ler(original, nome, pagina))
        iniciar(pid, proj, nome)
    except Exception as e:
        if not isinstance(e, ErroLeitura):
            logging.exception("Falha ao ler %s", pid)
        texto = str(e) if isinstance(e, ErroLeitura) else "Não consegui ler esta planta. Tente enviar outra versão do arquivo."
        (DADOS / pid / "erro.txt").write_text(texto, "utf-8")
        original.unlink(missing_ok=True)
    finally:
        em_leitura.discard(pid)


def iniciar(pid, proj, nome):
    sug = proj.get("sugestao") or {}
    proj.update(arquivo=nome, config=dict(titulo=sug.get("titulo", ""), local=sug.get("local", ""), contato="", paleta="natural", medidas=True, areas=True,
                                          arvores=True, tabela=True, norte=None))
    gravar(pid, proj)


@app.get("/api/projetos/{pid}", dependencies=[Depends(acesso)])
def obter(pid: str):
    if pid in em_leitura:
        return dict(id=pid, lendo=True)
    if re.fullmatch(r"[0-9a-f]{32}", pid) and (DADOS / pid).is_dir() and not (DADOS / pid / "projeto.json").exists():
        erro = DADOS / pid / "erro.txt"
        raise ErroLeitura(erro.read_text("utf-8") if erro.exists() else "A leitura foi interrompida. Envie a planta de novo.")
    return resposta(pid, abrir(pid))


class MudaFace(BaseModel):
    tipo: Literal["lote", "verde", "lazer", "institucional", "agua", "via", "outro", "ignorar"]
    numero: str = Field("", max_length=8)
    quadra: str = Field("", max_length=8)
    area: str = Field("", max_length=16, pattern=r"^(\d[\d.,]*( ha)?)?$")
    nome: str = Field("", max_length=60)
    toda_quadra: bool = False


class MudaTexto(BaseModel):
    t: str = Field("", max_length=60)
    oculto: bool = False


class Config(BaseModel):
    titulo: str = Field("", max_length=80)
    local: str = Field("", max_length=80)
    contato: str = Field("", max_length=240)
    paleta: Literal["natural", "vivo", "claro"] = "natural"
    medidas: bool = True
    areas: bool = True
    arvores: bool = True
    tabela: bool = True
    norte: float | None = Field(None, ge=-360, le=360)


class Estilos(BaseModel):
    nomes: list[str] = Field(min_length=1, max_length=200)


@app.put("/api/projetos/{pid}/faces/{fid}", dependencies=[Depends(acesso)])
def mudar_face(pid: str, fid: int, m: MudaFace):
    with trava:
        proj = abrir(pid)
        if not 0 <= fid < len(proj["faces"]):
            raise HTTPException(404, "Área não encontrada.")
        f = proj["faces"][fid]
        novo = {c: v.strip() if isinstance(v, str) else v for c, v in m.model_dump(exclude={"toda_quadra"}).items()}
        if novo["area"] != f["area"]:
            novo["area_origem"] = "informada" if novo["area"] else ""
        f.update(novo, aviso="")
        if m.toda_quadra and f["tipo"] == "lote":
            for v in vizinhos(proj, fid):
                v["quadra"] = f["quadra"]
            # o rótulo desenhado no mapa acompanha a correção
            for t in proj["textos"]:
                if t["tipo"] == "quadra" and any(poligono(v).distance(Point(t["x"], t["y"])) < 1 for v in vizinhos(proj, fid)):
                    t["valor"] = f["quadra"] or t["valor"]
        gravar(pid, proj)
    return resposta(pid, proj)


@app.put("/api/projetos/{pid}/textos/{tid}", dependencies=[Depends(acesso)])
def mudar_texto(pid: str, tid: int, m: MudaTexto):
    with trava:
        proj = abrir(pid)
        t = next((t for t in proj["textos"] if t["id"] == tid), None)
        if not t:
            raise HTTPException(404, "Texto não encontrado.")
        t.update(t=m.t.strip(), oculto=m.oculto, duvida=False)
        gravar(pid, proj)
    return resposta(pid, proj)


@app.put("/api/projetos/{pid}/faces/{fid}/juntar/{outra}", dependencies=[Depends(acesso)])
def juntar_faces(pid: str, fid: int, outra: int):
    with trava:
        proj = abrir(pid)
        if not (0 <= fid < len(proj["faces"]) and 0 <= outra < len(proj["faces"])):
            raise HTTPException(404, "Área não encontrada.")
        juntar(proj, fid, outra)
        gravar(pid, proj)
    return resposta(pid, proj)


@app.put("/api/projetos/{pid}/faces/{fid}/dividir", dependencies=[Depends(acesso)])
def dividir_face(pid: str, fid: int):
    with trava:
        proj = abrir(pid)
        if not 0 <= fid < len(proj["faces"]):
            raise HTTPException(404, "Área não encontrada.")
        dividir(proj, fid)
        gravar(pid, proj)
    return resposta(pid, proj)


@app.get("/api/projetos/{pid}/original.jpg", dependencies=[Depends(acesso)])
def original_jpg(pid: str):
    import cv2
    destino = pasta(pid) / "original.jpg"
    if not destino.exists():
        pdf = pasta(pid) / "original.pdf"
        if not pdf.exists():
            raise HTTPException(404, "Só PDFs têm visualização do original.")
        rgb, _ = desenhar_pagina(pdf, abrir(pid)["pagina"], 3400)
        cv2.imwrite(str(destino), rgb[..., ::-1], [cv2.IMWRITE_JPEG_QUALITY, 80])
    return FileResponse(destino, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.put("/api/projetos/{pid}/config", dependencies=[Depends(acesso)])
def mudar_config(pid: str, c: Config):
    with trava:
        proj = abrir(pid)
        proj["config"] = c.model_dump()
        gravar(pid, proj)
    return resposta(pid, proj)


@app.put("/api/projetos/{pid}/estilos", dependencies=[Depends(acesso)])
def mudar_estilos(pid: str, e: Estilos):
    """Refaz a leitura com outras linhas do projeto. As correções manuais recomeçam."""
    antigo = abrir(pid)
    original = next(p for p in pasta(pid).glob("original.*") if p.suffix != ".jpg")
    with leitura_unica:
        novo = analisar(ler(original, original.name, antigo["pagina"], antigo.get("ocr")), e.nomes)
    novo.update(arquivo=antigo["arquivo"], config=antigo["config"])
    with trava:
        gravar(pid, novo)
    return resposta(pid, novo)


@app.get("/api/projetos/{pid}/mapa.{formato}", dependencies=[Depends(acesso)])
def mapa(pid: str, formato: Literal["svg", "pdf", "png"], edicao: bool = False, original: bool = False):
    proj = abrir(pid)
    if formato == "svg":
        return Response(desenho.svg(proj, edicao, f"/api/projetos/{pid}/original.jpg" if original else None), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
    base = re.sub(r"[^a-z0-9]+", "-", desenho.limpo(proj["config"]["titulo"] or "mapa").lower()).strip("-") or "mapa"
    corpo, tipo = (desenho.pdf(proj), "application/pdf") if formato == "pdf" else (desenho.png(proj), "image/png")
    return Response(corpo, media_type=tipo, headers={"Content-Disposition": f'attachment; filename="{base}-humanizado.{formato}"'})
