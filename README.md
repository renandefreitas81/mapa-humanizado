# Mapa Humanizado

Recebe a planta 2D de um loteamento (qualquer PDF, inclusive digitalizado, ou DXF) e devolve um mapa humanizado em PDF ou PNG, pronto para apresentar a clientes.

## Como funciona

1. **Leitura:** extrai linhas e textos do projeto e escolhe sozinho quais linhas são divisas, separando curvas de nível, carimbo e moldura.
2. **Reconhecimento:** identifica lotes, quadras, ruas, áreas verdes e institucionais, medidas e áreas.
3. **Conferência:** avisa sobre número repetido, sequência incompleta, número fora de lote e área escrita diferente do desenho. Tudo pode ser corrigido na tela.
4. **Saída:** PDF em formato A2, com relação de lotes opcional, ou PNG de 4200 px.

Números, medidas e áreas são copiados como estão no projeto. Área calculada pelo desenho sai marcada com `*`.

## Limites atuais

- PDF digitalizado é lido por OCR e sempre exige conferência: números podem sair errados ou em branco. Medida que não bate com o desenho fica escondida até alguém confirmar.
- Se as letras do PDF foram convertidas em desenho (fontes SHX), os textos também passam pelo OCR. O DXF é mais seguro.
- DWG precisa ser salvo como DXF ou exportado em PDF.
- Ruas são desenhadas a partir do espaço entre quadras e dos nomes de rua. A largura é ilustrativa.

## Rodar

```sh
pip install -r requirements-dev.txt   # também precisa da biblioteca cairo, do Tesseract com português e da fonte Open Sans
uvicorn app.main:app --reload
pytest
```

| Variável | Uso |
| --- | --- |
| `SENHA_ACESSO` | Senha para entrar (qualquer usuário). Sem ela, o sistema fica aberto. |
| `PASTA_DADOS` | Onde ficam os projetos. No Docker, `/dados`: monte um volume ali. |

O loteamento em `exemplos/` é fictício e serve só para testes.
