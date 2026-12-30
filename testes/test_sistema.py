import io
import sys
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parents[1]))
from app import main  # noqa: E402
from app.analise import interpretar, valor  # noqa: E402

EXEMPLOS = Path(__file__).parents[1] / "exemplos"


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DADOS", tmp_path)
    return TestClient(main.app)


def enviar(cliente, nome):
    r = cliente.post("/api/projetos", files={"arquivo": (nome, (EXEMPLOS / nome).read_bytes())})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("nome", ["loteamento-exemplo.pdf", "loteamento-exemplo.dxf"])
def test_le_todos_os_lotes_e_copia_os_dados(cliente, nome):
    p = enviar(cliente, nome)
    lotes = [f for f in p["faces"] if f["tipo"] == "lote"]
    assert Counter(f["quadra"] for f in lotes) == {"A": 18, "B": 18, "C": 18, "D": 16}
    assert {(f["quadra"], f["numero"]) for f in lotes} == {(q, f"{n:02d}") for q, t in zip("ABCD", (18, 18, 18, 16)) for n in range(1, t + 1)}
    assert all(f["area"] == ("350,00" if f["quadra"] == "D" else "360,00") for f in lotes)
    assert Counter(t["t"] for t in p["textos"] if t["tipo"] == "medida") == {"12,00": 54, "30,00": 54, "12,50": 16, "28,00": 16}
    assert p["avisos"] == []


def test_correcao_e_exportacao(cliente):
    p = enviar(cliente, "loteamento-exemplo.pdf")
    f = next(f for f in p["faces"] if f["tipo"] == "lote" and f["quadra"] == "A" and f["numero"] == "05")
    r = cliente.put(f"/api/projetos/{p['id']}/faces/{f['id']}", json={**{c: f[c] for c in ("tipo", "quadra", "nome")}, "numero": "06", "area": "500,00"}).json()
    textos = " ".join(a["texto"] for a in r["avisos"])
    assert "mais de uma vez" in textos and "500,00" in textos and "não encontrei o(s) lote(s) 5" in textos
    from pypdf import PdfReader
    pdf = PdfReader(io.BytesIO(cliente.get(f"/api/projetos/{p['id']}/mapa.pdf").content))
    assert len(pdf.pages) == 2 and "360,00" in pdf.pages[0].extract_text()
    assert cliente.get(f"/api/projetos/{p['id']}/mapa.png").content[:4] == b"\x89PNG"


def test_texto_da_pessoa_e_escapado(cliente):
    p = enviar(cliente, "loteamento-exemplo.dxf")
    cliente.put(f"/api/projetos/{p['id']}/config", json={"titulo": "<script>x</script>"})
    assert "<script>" not in cliente.get(f"/api/projetos/{p['id']}/mapa.svg").text


def test_arquivos_recusados(cliente):
    for nome in ("a.dwg", "a.pdf", "a.txt"):
        assert cliente.post("/api/projetos", files={"arquivo": (nome, b"nada")}).status_code == 422
    assert cliente.get("/api/projetos/..").status_code == 404


def test_senha(cliente, monkeypatch):
    monkeypatch.setattr(main, "SENHA", "segredo-teste")
    assert cliente.get("/").status_code == 401
    assert cliente.get("/", auth=("x", "segredo-teste")).status_code == 200


@pytest.mark.parametrize("texto,tipo,val", [
    ("LOTE 12", "lote", "12"), ("Lt. 07A", "lote", "07A"), ("LOTE 5 - 300,00 m²", "lote", "5"), ("15", "lote", "15"),
    ("QD. 3", "quadra", "3"), ("Q-B", "quadra", "B"), ("12,50 m", "medida", None), ("RUA 7", "rua", None),
    ("MS-080", "rua", None), ("ÁREA VERDE 1", "rotulo", "verde"), ("A=1.250,50m2", "area", None)])
def test_interpreta_textos(texto, tipo, val):
    t = interpretar([dict(t=texto)])[0]
    assert t["tipo"] == tipo and t.get("valor") == val


def test_valores():
    assert valor("1.250,50") == 1250.5 and valor("360.00") == 360 and valor("1.250") == 1250
