"""Servidor do Mapa Humanizado."""
import json
import os
import re
import secrets
import threading
import uuid
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from . import desenho
from .analise import analisar, conferir
from .leitura import ErroLeitura, ler

DADOS = Path(os.environ.get("PASTA_DADOS", "dados"))
SENHA = os.environ.get("SENHA_ACESSO", "")
LIMITE = 40 * 1024 * 1024
trava = threading.Lock()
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
                escala_origem=proj["escala_origem"], estilos=proj["estilos"], resumo=desenho.resumo(proj), avisos=conferir(proj),
                faces=[{c: f[c] for c in ("id", "tipo", "numero", "quadra", "area", "area_calc", "nome")} for f in proj["faces"]],
                textos=[t for t in proj["textos"] if t["tipo"] in ("medida", "rua")])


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
    pid = uuid.uuid4().hex
    (DADOS / pid).mkdir(parents=True)
    original = DADOS / pid / f"original.{ext}"
    original.write_bytes(conteudo)
    try:
        proj = analisar(ler(original, nome, pagina))
    except Exception:
        original.unlink()
        (DADOS / pid).rmdir()
        raise
    proj.update(arquivo=nome, config=dict(titulo="", local="", contato="", paleta="natural", medidas=True, areas=True,
                                          arvores=True, tabela=True, norte=None))
    gravar(pid, proj)
    return resposta(pid, proj)


@app.get("/api/projetos/{pid}", dependencies=[Depends(acesso)])
def obter(pid: str):
    return resposta(pid, abrir(pid))


class MudaFace(BaseModel):
    tipo: Literal["lote", "verde", "lazer", "institucional", "agua", "via", "outro", "ignorar"]
    numero: str = Field("", max_length=8)
    quadra: str = Field("", max_length=8)
    area: str = Field("", max_length=16, pattern=r"^(\d[\d.,]*)?$")
    nome: str = Field("", max_length=60)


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
        novo = {c: v.strip() if isinstance(v, str) else v for c, v in m.model_dump().items()}
        if novo["area"] != f["area"]:
            novo["area_origem"] = "informada" if novo["area"] else ""
        f.update(novo, aviso="")
        gravar(pid, proj)
    return resposta(pid, proj)


@app.put("/api/projetos/{pid}/textos/{tid}/alternar", dependencies=[Depends(acesso)])
def alternar_texto(pid: str, tid: int):
    with trava:
        proj = abrir(pid)
        t = next((t for t in proj["textos"] if t["id"] == tid), None)
        if not t:
            raise HTTPException(404, "Texto não encontrado.")
        t["oculto"] = not t["oculto"]
        gravar(pid, proj)
    return resposta(pid, proj)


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
    original = next(pasta(pid).glob("original.*"))
    novo = analisar(ler(original, original.name, antigo["pagina"]), e.nomes)
    novo.update(arquivo=antigo["arquivo"], config=antigo["config"])
    with trava:
        gravar(pid, novo)
    return resposta(pid, novo)


@app.get("/api/projetos/{pid}/mapa.{formato}", dependencies=[Depends(acesso)])
def mapa(pid: str, formato: Literal["svg", "pdf", "png"], edicao: bool = False):
    proj = abrir(pid)
    if formato == "svg":
        return Response(desenho.svg(proj, edicao), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
    base = re.sub(r"[^a-z0-9]+", "-", desenho.limpo(proj["config"]["titulo"] or "mapa").lower()).strip("-") or "mapa"
    corpo, tipo = (desenho.pdf(proj), "application/pdf") if formato == "pdf" else (desenho.png(proj), "image/png")
    return Response(corpo, media_type=tipo, headers={"Content-Disposition": f'attachment; filename="{base}-humanizado.{formato}"'})
