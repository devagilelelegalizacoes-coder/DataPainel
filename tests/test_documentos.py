"""Envio e abertura de documentos: só PDF e imagem entram, e nada antigo abre como página.

Os testes sobem a aplicação em uma porta local e fazem requisições HTTP reais. Só o acesso ao banco
é substituído por dados em memória. Nenhum fornecedor é chamado.

Rodar na raiz do projeto: python -m pytest
"""

import gzip
import io
import os
import threading
import time
from types import SimpleNamespace

import pytest
import requests
import uvicorn
from PIL import Image
from reportlab.pdfgen import canvas

os.environ.setdefault("SESSION_SECRET_KEY", "chave-so-de-teste")

from app import templates as modulo_templates  # noqa: E402
from app.consulta_types import ConsultaType  # noqa: E402
from app.documentos import TAMANHO_MAX_DOCUMENTO, detectar_tipo  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import auth, consultas, operador  # noqa: E402

HTML = b"<!doctype html><html><body><script>alert(document.cookie)</script></body></html>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
SALDO_INICIAL = 100


def imagem(formato: str, **opcoes) -> bytes:
    saida = io.BytesIO()
    Image.new("RGB", (40, 30), "navy").save(saida, formato, **opcoes)
    return saida.getvalue()


def pdf() -> bytes:
    saida = io.BytesIO()
    pagina = canvas.Canvas(saida)
    pagina.drawString(50, 750, "Carteirinha")
    pagina.save()
    return saida.getvalue()


ACEITOS = {
    "pdf": (pdf(), "application/pdf"),
    "pdf-com-bom": (b"\xef\xbb\xbf\r\n" + pdf(), "application/pdf"),
    "jpeg": (imagem("JPEG"), "image/jpeg"),
    "jpeg-mpo": (
        imagem("MPO", save_all=True, append_images=[Image.new("RGB", (40, 30), "red")]),
        "image/jpeg",
    ),
    "png": (imagem("PNG"), "image/png"),
    "webp": (imagem("WEBP"), "image/webp"),
}

RECUSADOS = {
    "html": HTML,
    "svg": SVG,
    "html-com-pdf-no-meio": HTML + b"\n%PDF-1.4\n%%EOF",
    "html-com-assinatura-png": b"\x89PNG\r\n\x1a\n" + HTML,
    "pdf-cortado": b"%PDF-1.4\n" + HTML,
    "gif": imagem("GIF"),
    "zip": b"PK\x03\x04" + b"\x00" * 40,
}


@pytest.mark.parametrize("nome", ACEITOS)
def test_detecta_pdf_e_imagem_pelo_conteudo(nome):
    conteudo, tipo = ACEITOS[nome]
    assert detectar_tipo(conteudo) == tipo


@pytest.mark.parametrize("nome", RECUSADOS)
def test_nao_reconhece_outros_conteudos(nome):
    assert detectar_tipo(RECUSADOS[nome]) is None


@pytest.fixture(scope="module")
def url():
    servidor = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_level="warning"))
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    limite = time.monotonic() + 10
    while not servidor.started:
        assert time.monotonic() < limite, "o servidor de teste não subiu"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{servidor.servers[0].sockets[0].getsockname()[1]}"
    servidor.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def banco(monkeypatch):
    estado = SimpleNamespace(
        saldo=SALDO_INICIAL, cadastros=[], consultas=[], documentos=[], concluidas=[], armazenado=None
    )
    usuario = {
        "id": 1, "name": "Teste", "email": "teste@exemplo.com", "credits": SALDO_INICIAL,
        "is_admin": 0, "is_operador": 1, "tipo_profissional": "despachante",
    }
    consulta = {
        "id": 5, "user_id": 1, "operador_id": 1, "status": "em_atendimento", "tipo": "manual",
        "placa": "ABC1D23", "custo_creditos": 7,
    }
    tipo = ConsultaType(
        id="manual", nome="Manual", descricao="", icone="", custo_creditos=7, campo_label="Placa",
        campo_placeholder="", disponivel=True, manual=True, documentos_exigidos="RG, CPF",
    )

    def debitar(user_id, valor):
        estado.saldo -= valor

    def registrar(**dados):
        estado.consultas.append(dados)
        return 5

    def documento_armazenado(_id):
        conteudo, nome, tipo_informado = estado.armazenado
        blob = gzip.compress(conteudo)
        return {
            "consulta_id": 5,
            "documento_blob": blob, "documento_nome": nome, "documento_tipo": tipo_informado,
            "arquivo_blob": blob, "arquivo_nome": nome, "arquivo_tipo": tipo_informado,
            "anexo_blob": blob, "anexo_nome": nome, "anexo_tipo": tipo_informado,
        }

    substituicoes = {
        auth: {
            "get_user_by_email": lambda email: None,
            "criar_pre_cadastro": lambda **dados: estado.cadastros.append(dados),
        },
        operador: {
            "get_current_user": lambda request: usuario,
            "get_documento_cadastro": documento_armazenado,
            "get_documento_consulta": documento_armazenado,
            "get_consulta_por_id": lambda _id: consulta,
            "get_consulta_type": lambda _id: tipo,
            "listar_documentos_consulta": lambda _id: [],
            "concluir_consulta_manual": lambda **dados: estado.concluidas.append(dados),
        },
        consultas: {
            "get_current_user": lambda request: usuario,
            "get_user_by_id": lambda _id: usuario,
            "get_consulta": lambda _id, user_id: consulta,
            "get_consulta_type": lambda _id: tipo,
            "get_anexo": documento_armazenado,
            "get_documento_consulta": documento_armazenado,
            "listar_consulta_types": lambda: [tipo],
            "listar_consultas": lambda user_id, limit: [],
            "resolver_custo": lambda user, t: 7,
            "resolver_custos": lambda user, tipos: {"manual": 7},
            "debitar_creditos": debitar,
            "registrar_consulta": registrar,
            "salvar_documento_consulta": lambda **dados: estado.documentos.append(dados),
        },
    }
    for modulo, funcoes in substituicoes.items():
        for nome, funcao in funcoes.items():
            monkeypatch.setattr(modulo, nome, funcao)

    globais = modulo_templates.templates.env.globals
    config = {"nome_sistema": "DataPainel", "tem_logo_login": False, "tem_favicon": False}
    monkeypatch.setitem(globais, "get_config", lambda: config)
    monkeypatch.setitem(globais, "get_chat_nao_lidas", lambda user: 0)
    monkeypatch.setitem(globais, "get_fila_pendentes", lambda user: 0)
    return estado


def cadastrar(url, conteudo, nome, tipo):
    return requests.post(
        f"{url}/registro",
        data={
            "name": "Cliente", "email": "cliente@exemplo.com", "password": "senha",
            "tipo_profissional": "despachante", "cnpj_ou_carteirinha": "123", "aceite_termos": "on",
        },
        files={"documento": (nome, conteudo, tipo)},
    )


@pytest.mark.parametrize(
    "nome,tipo",
    [("doc.html", "text/html"), ("doc.pdf", "application/pdf"), ("doc.jpg", "image/jpeg")],
)
def test_cadastro_recusa_html_mesmo_disfarcado(url, banco, nome, tipo):
    resposta = cadastrar(url, HTML, nome, tipo)
    assert resposta.status_code == 400
    assert "Arquivo não aceito" in resposta.text
    assert banco.cadastros == []


@pytest.mark.parametrize("caso", ACEITOS)
def test_cadastro_grava_o_tipo_real_e_nao_o_informado(url, banco, caso):
    conteudo, tipo = ACEITOS[caso]
    resposta = cadastrar(url, conteudo, "documento", "text/html")
    assert resposta.status_code == 200
    assert banco.cadastros[0]["documento_tipo"] == tipo
    assert gzip.decompress(banco.cadastros[0]["documento_blob"]) == conteudo


@pytest.mark.parametrize(
    "conteudo,mensagem",
    [(b"", "vazio"), (pdf() + b"0" * TAMANHO_MAX_DOCUMENTO, "muito grande")],
    ids=["vazio", "acima-de-8mb"],
)
def test_cadastro_recusa_vazio_e_grande_demais(url, banco, conteudo, mensagem):
    resposta = cadastrar(url, conteudo, "doc.pdf", "application/pdf")
    assert resposta.status_code == 400
    assert mensagem in resposta.text
    assert banco.cadastros == []


def test_consulta_recusa_html_sem_cobrar(url, banco):
    resposta = requests.post(
        f"{url}/consultas/manual",
        data={"placa": "ABC1D23"},
        files={
            "documento_1": ("rg.pdf", pdf(), "application/pdf"),
            "documento_2": ("cpf.pdf", HTML, "application/pdf"),
        },
    )
    assert "CPF: Arquivo não aceito" in resposta.text
    assert banco.saldo == SALDO_INICIAL
    assert banco.consultas == banco.documentos == []


def test_consulta_com_documentos_validos_cobra_e_grava(url, banco):
    resposta = requests.post(
        f"{url}/consultas/manual",
        data={"placa": "ABC1D23"},
        files={
            "documento_1": ("rg.pdf", pdf(), "text/html"),
            "documento_2": ("cpf.png", imagem("PNG"), "text/html"),
        },
        allow_redirects=False,
    )
    assert resposta.status_code == 303
    assert banco.saldo == SALDO_INICIAL - 7
    assert [(d["nome_documento"], d["arquivo_tipo"]) for d in banco.documentos] == [
        ("RG", "application/pdf"),
        ("CPF", "image/png"),
    ]


def test_operador_nao_anexa_html_e_mantem_a_observacao(url, banco):
    resposta = requests.post(
        f"{url}/operador/5/concluir",
        data={"observacao": "Texto já digitado"},
        files={"arquivo": ("resultado.pdf", HTML, "application/pdf")},
    )
    assert resposta.status_code == 400
    assert "Arquivo não aceito" in resposta.text
    assert "Texto já digitado" in resposta.text
    assert banco.concluidas == []


ROTAS_ABERTURA = [
    "/operador/cadastros/9/documento",
    "/operador/5/documentos/3",
    "/consultas/historico/5/documentos/3",
    "/consultas/historico/5/anexo",
]


@pytest.mark.parametrize("rota", ROTAS_ABERTURA)
@pytest.mark.parametrize("conteudo", [HTML, SVG], ids=["html", "svg"])
def test_html_antigo_so_pode_ser_baixado(url, banco, rota, conteudo):
    banco.armazenado = (conteudo, "golpe.html", "text/html")
    resposta = requests.get(url + rota)
    assert resposta.status_code == 200
    assert resposta.headers["Content-Type"] == "application/octet-stream"
    assert resposta.headers["Content-Disposition"] == "attachment; filename*=UTF-8''golpe.html.bin"
    assert resposta.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize("rota", ROTAS_ABERTURA)
def test_pdf_antigo_abre_com_o_tipo_real(url, banco, rota):
    banco.armazenado = (pdf(), "carteirinha.pdf", "text/html")
    resposta = requests.get(url + rota)
    assert resposta.headers["Content-Type"] == "application/pdf"
    assert resposta.headers["X-Content-Type-Options"] == "nosniff"
    esperado = "attachment" if rota.endswith("/anexo") else "inline"
    assert resposta.headers["Content-Disposition"].startswith(f"{esperado};")
    assert resposta.content == banco.armazenado[0]


@pytest.mark.parametrize(
    "conteudo,nome,esperado",
    [
        (HTML, "foto.heic", "attachment; filename*=UTF-8''foto.heic"),
        (pdf(), "golpe.html", "inline; filename*=UTF-8''golpe.html.pdf"),
        (pdf(), None, "inline; filename*=UTF-8''documento.pdf"),
        (pdf(), 'a"; x="\r\nSet-Cookie: b.pdf', "inline; filename*=UTF-8''a%22%3B%20x%3D%22Set-Cookie%3A%20b.pdf"),
        (pdf(), "habilitação – 😀.pdf", "inline; filename*=UTF-8''habilita%C3%A7%C3%A3o%20%E2%80%93%20%F0%9F%98%80.pdf"),
    ],
    ids=["antigo-nao-aceito", "extensao-errada", "sem-nome", "aspas-e-quebra", "acentos-e-emoji"],
)
def test_nome_do_arquivo_na_resposta(url, banco, conteudo, nome, esperado):
    banco.armazenado = (conteudo, nome, "text/html")
    resposta = requests.get(f"{url}/operador/cadastros/9/documento")
    assert resposta.status_code == 200
    assert resposta.headers["Content-Disposition"] == esperado
