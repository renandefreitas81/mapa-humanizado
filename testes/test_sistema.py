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


def mandar(cliente, nome, conteudo):
    import time
    r = cliente.post("/api/projetos", files={"arquivo": (nome, conteudo)})
    while r.status_code == 200 and r.json().get("lendo"):
        time.sleep(.1)
        r = cliente.get(f"/api/projetos/{r.json()['id']}")
    return r


def enviar(cliente, nome):
    r = mandar(cliente, nome, (EXEMPLOS / nome).read_bytes())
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
        assert mandar(cliente, nome, b"nada").status_code == 422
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


def digitalizar(dpi=200):
    """Transforma o exemplo em PDF só de imagem, torto, com sombra e ruído."""
    import cv2
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image
    im = np.array(pdfium.PdfDocument(str(EXEMPLOS / "loteamento-exemplo.pdf"))[0].render(scale=dpi / 72).to_pil().convert("RGB"))
    h, w = im.shape[:2]
    im = cv2.warpAffine(im, cv2.getRotationMatrix2D((w / 2, h / 2), .6, 1), (w, h), borderValue=(255,) * 3, flags=cv2.INTER_CUBIC)
    im = im * np.linspace(.82, 1, w)[None, :, None] + np.random.default_rng(1).normal(0, 6, im.shape)
    b = io.BytesIO()
    Image.fromarray(np.clip(im, 0, 255).astype("uint8")).save(b, "PDF", resolution=dpi, quality=70)
    return b.getvalue()


def test_pdf_digitalizado_e_correcoes(cliente):
    p = mandar(cliente, "scan.pdf", digitalizar()).json()
    lotes = [f for f in p["faces"] if f["tipo"] == "lote"]
    assert p["digitalizado"] and 62 <= len(lotes) <= 71
    assert sum(f["area"] in ("350,00", "360,00") for f in lotes) >= 45
    assert not {t["t"] for t in p["textos"] if t["tipo"] == "medida" and not t["oculto"]} - {"12,00", "30,00", "12,50", "28,00"}
    assert "lidos da imagem" in p["avisos"][0]["texto"]
    u = f"/api/projetos/{p['id']}"
    f = lotes[0]
    r = cliente.put(f"{u}/faces/{f['id']}", json=dict(tipo="lote", numero="01", quadra="Z", area=f["area"], toda_quadra=True)).json()
    assert 14 <= sum(x["quadra"] == "Z" for x in r["faces"]) <= 19
    t = next(t for t in p["textos"] if t["tipo"] == "medida")
    r = cliente.put(f"{u}/textos/{t['id']}", json=dict(t="9,99")).json()
    assert next(x for x in r["textos"] if x["id"] == t["id"])["t"] == "9,99"
    assert cliente.get(f"{u}/original.jpg").status_code == 200
    r = cliente.put(f"{u}/estilos", json=dict(nomes=["Traços médios e escuros"]))
    assert r.status_code == 200, r.text
    assert cliente.get(f"{u}/mapa.pdf").status_code == 200


def test_pdf_sem_planta_tambem_e_aceito(cliente):
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    c.drawString(100, 700, "Contrato de compra e venda")
    c.save()
    r = mandar(cliente, "texto.pdf", b.getvalue())
    assert r.status_code == 200 and any("Nenhum lote" in a["texto"] for a in r.json()["avisos"])
    assert cliente.get(f"/api/projetos/{r.json()['id']}/mapa.svg?edicao=true").status_code == 200


def test_juntar_areas(cliente):
    p = enviar(cliente, "loteamento-exemplo.pdf")
    por = {(f["quadra"], f["numero"]): f["id"] for f in p["faces"]}
    u = f"/api/projetos/{p['id']}/faces"
    r = cliente.put(f"{u}/{por['A', '01']}/juntar/{por['A', '02']}").json()
    assert abs(r["faces"][por["A", "01"]]["area_calc"] - 720) < 5
    assert cliente.put(f"{u}/{por['A', '01']}/juntar/{por['D', '02']}").status_code == 422
    r = cliente.put(f"{u}/{por['A', '01']}/dividir").json()
    assert r["resumo"]["lotes"] == 70 and r["faces"][-1]["area_calc"] is None


def test_imagem_limpa_de_cad_com_numero_em_circulo(cliente):
    """Planta em imagem colorida: curvas vermelhas por cima, número em círculo azul girado, cota encostada na divisa."""
    import math

    from PIL import Image, ImageDraw, ImageFont
    import matplotlib.font_manager as fm
    fonte = lambda t: ImageFont.truetype(fm.findfont("DejaVu Sans"), t)
    im = Image.new("RGB", (4960, 3508), "white")
    d = ImageDraw.Draw(im)
    n = 0
    for fila in range(2):
        for col in range(9):
            n += 1
            x, y = 600 + col * 240, 900 + fila * 500
            d.rectangle([x, y, x + 240, y + 500], outline="black", width=3)
            d.text((x + 120, y + 260), "480,00 m²", fill="black", font=fonte(26), anchor="mm")
            d.text((x + 120, y + 485), "12,00 m", fill="black", font=fonte(20), anchor="mm")
            t = Image.new("RGBA", (90, 90))
            e = ImageDraw.Draw(t)
            e.ellipse([12, 12, 78, 78], outline=(0, 0, 255, 255), width=2)
            e.text((45, 45), f"{n:02d}", fill=(0, 0, 255, 255), font=fonte(30), anchor="mm")
            t = t.rotate(-35 + col * 8, resample=Image.BICUBIC)
            im.paste(t, (x + 75, y + 60), t)
    for k in range(12):
        d.line([(400 + i * 60, 800 + k * 100 + 30 * math.sin(i / 4)) for i in range(45)], fill=(200, 60, 50), width=2)
    b = io.BytesIO()
    im.save(b, "PDF", resolution=300, quality=98)
    p = mandar(cliente, "limpa.pdf", b.getvalue()).json()
    lotes = [f for f in p["faces"] if f["tipo"] == "lote"]
    assert len(lotes) == 18 and sum(f["area"] == "480,00" for f in lotes) == 18
    assert len({f["numero"] for f in lotes} & {f"{i:02d}" for i in range(1, 19)}) >= 16
    assert sum(t["copiada"] for t in p["textos"]) >= 14
