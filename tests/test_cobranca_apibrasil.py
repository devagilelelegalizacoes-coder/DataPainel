"""Cobrança das consultas da APIBrasil: erro devolve o crédito, sucesso cobra.

Nenhum teste chama o fornecedor nem o banco. A resposta HTTP é simulada no transporte do
`requests`, e o saldo do cliente fica em memória. O restante é o código real: a rota
`consultas_submit`, o dispatcher e cada integração.

Rodar na raiz do projeto: python -m pytest
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
import requests

from app.consulta_types import ConsultaType
from app.routers import consultas

SALDO_INICIAL = 100
CUSTO = 7

TIPOS_APIBRASIL = [
    "agregados-propria",
    "analitico-veicular",
    "base-nacional-v2",
    "csv-completa",
    "debitos-v4",
    "estadual",
    "gravame",
    "leilao",
    "nacional",
    "relatorio-veicular",
    "veicular-agrupados",
]

DADOS = {"placa": "ABC1D23", "marca": "FIAT"}

CONCLUIDO = {"codigo": "1", "descricao": "CONSULTA CONCLUIDA COM SUCESSO"}
DADOS_CSV = {
    "veicular": {
        "renainf": {"ocorrencias": [], "qtd_ocorrencias": "0", "status_retorno": CONCLUIDO},
        "comunicado_venda": {"ocorrencias": [], "quantidade_ocorrencias": "0", "status_retorno": CONCLUIDO},
    }
}


def dados_de(tipo_id: str) -> dict:
    return DADOS_CSV if tipo_id == "csv-completa" else DADOS


def corpo_sucesso(tipo_id: str) -> dict:
    chave = "veicular-agrupados" if tipo_id == "veicular-agrupados" else "data"
    return {"error": False, "message": "Consulta realizada", "balance": "97,360", chave: dados_de(tipo_id)}


@pytest.fixture
def cenario(monkeypatch):
    """Cliente com SALDO_INICIAL créditos e um fornecedor que responde o que o teste definir."""
    estado = SimpleNamespace(saldo=SALDO_INICIAL, registros=[], status=200, conteudo=b"{}", chamadas=0)

    def enviar(self, request, **kwargs):
        estado.chamadas += 1
        resposta = requests.Response()
        resposta.status_code = estado.status
        resposta._content = estado.conteudo
        resposta.url = request.url
        resposta.request = request
        return resposta

    def debitar(user_id, valor):
        estado.saldo -= valor

    def estornar(user_id, valor):
        estado.saldo += valor

    def registrar(**campos):
        estado.registros.append(campos)
        return len(estado.registros)

    usuario = {"id": 1, "tipo_profissional": "despachante"}

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", enviar)
    monkeypatch.setenv("APIBRASIL_BEARER_TOKEN", "token-de-teste")
    monkeypatch.setattr("app.saldo_apibrasil.registrar_saldo_observado", lambda centavos: None)
    monkeypatch.setattr(consultas, "get_current_user", lambda request: usuario)
    monkeypatch.setattr(consultas, "get_user_by_id", lambda user_id: usuario)
    monkeypatch.setattr(consultas, "get_consulta_type", criar_tipo)
    monkeypatch.setattr(consultas, "listar_consulta_types", lambda: [])
    monkeypatch.setattr(consultas, "listar_consultas", lambda user_id, limit: [])
    monkeypatch.setattr(consultas, "resolver_custo", lambda user, tipo: CUSTO)
    monkeypatch.setattr(consultas, "resolver_custos", lambda user, tipos: {})
    monkeypatch.setattr(consultas, "debitar_creditos", debitar)
    monkeypatch.setattr(consultas, "estornar_creditos", estornar)
    monkeypatch.setattr(consultas, "registrar_consulta", registrar)
    monkeypatch.setattr(
        consultas, "templates", SimpleNamespace(TemplateResponse=lambda request, nome, contexto: contexto)
    )
    return estado


def criar_tipo(tipo_id: str) -> ConsultaType:
    return ConsultaType(
        id=tipo_id,
        nome=tipo_id,
        descricao="",
        icone="",
        custo_creditos=CUSTO,
        campo_label="Placa",
        campo_placeholder="",
        disponivel=True,
    )


def consultar(cenario, tipo_id: str, corpo, status: int = 200):
    cenario.status = status
    cenario.conteudo = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
    resposta = asyncio.run(
        consultas.consultas_submit(
            request=None,
            tipo_id=tipo_id,
            placa="ABC1D23",
            documento_1=None,
            documento_2=None,
            documento_3=None,
            documento_4=None,
            documento_5=None,
        )
    )
    assert cenario.chamadas == 1
    assert len(cenario.registros) == 1
    return resposta, cenario.registros[0]


@pytest.mark.parametrize("tipo_id", TIPOS_APIBRASIL)
def test_sucesso_cobra(cenario, tipo_id):
    _, registro = consultar(cenario, tipo_id, corpo_sucesso(tipo_id))

    assert cenario.saldo == SALDO_INICIAL - CUSTO
    assert registro["status"] == "sucesso"
    assert registro["custo_creditos"] == CUSTO
    assert json.loads(registro["resultado_json"])["data"] == dados_de(tipo_id)


@pytest.mark.parametrize("tipo_id", TIPOS_APIBRASIL)
def test_erro_com_http_200_devolve_credito(cenario, tipo_id):
    corpo = {"error": True, "message": "Placa não encontrada", "balance": "97,360"}
    contexto, registro = consultar(cenario, tipo_id, corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"
    assert registro["custo_creditos"] == 0
    assert registro["erro_mensagem"] == "Placa não encontrada"
    assert "créditos estornados" in contexto["erro"]


@pytest.mark.parametrize("tipo_id", TIPOS_APIBRASIL)
def test_erro_com_http_200_e_dados_devolve_credito(cenario, tipo_id):
    corpo = {**corpo_sucesso(tipo_id), "error": True, "message": "Falha na origem"}
    _, registro = consultar(cenario, tipo_id, corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


@pytest.mark.parametrize("tipo_id", TIPOS_APIBRASIL)
@pytest.mark.parametrize(
    "corpo",
    [b"", b"<html>erro</html>", {}, [], {"error": False, "message": "ok", "balance": "97,360"}],
    ids=["vazio", "html", "objeto-vazio", "lista", "so-controle"],
)
def test_http_200_sem_resultado_devolve_credito(cenario, tipo_id, corpo):
    _, registro = consultar(cenario, tipo_id, corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


@pytest.mark.parametrize("tipo_id", TIPOS_APIBRASIL)
@pytest.mark.parametrize("status", [400, 402, 500])
def test_erro_http_devolve_credito(cenario, tipo_id, status):
    _, registro = consultar(cenario, tipo_id, {"error": True, "message": "Falhou"}, status=status)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


@pytest.mark.parametrize("tipo_id", ["gravame", "leilao"])
def test_consulta_concluida_sem_registros_cobra(cenario, tipo_id):
    """Lista vazia sem erro é resposta válida ("nada consta"), não falha."""
    _, registro = consultar(cenario, tipo_id, {"error": False, "message": "ok", "data": []})

    assert cenario.saldo == SALDO_INICIAL - CUSTO
    assert registro["status"] == "sucesso"


@pytest.mark.parametrize(
    "blocos",
    [
        {"fipe": {"error": True, "message": "Falha na origem"}},
        {"agregados-propria": DADOS, "fipe": {"error": True, "message": "Falha na origem"}},
        {},
    ],
    ids=["so-erro", "erro-parcial", "vazio"],
)
def test_agrupados_com_bloco_com_erro_devolve_credito(cenario, blocos):
    corpo = {"error": False, "message": "ok", "veicular-agrupados": blocos}
    _, registro = consultar(cenario, "veicular-agrupados", corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


def test_agrupados_com_erro_so_no_resumo_devolve_credito(cenario):
    corpo = {
        "error": False,
        "veicular-agrupados": {"agregados-propria": {"error": False, "data": DADOS}},
        "agrupados_errors": [{"tipo": "fipe"}],
    }
    _, registro = consultar(cenario, "veicular-agrupados", corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


def test_agrupados_no_formato_documentado_cobra(cenario):
    """Formato do exemplo em doc.apibrasil.io (um bloco por consulta, lista de erros vazia)."""
    blocos = {
        nome: {"error": False, "data": DADOS}
        for nome in ("agregados-propria", "fipe", "proprietario-atual")
    }
    corpo = {"error": False, "veicular-agrupados": blocos, "agrupados_errors": []}
    _, registro = consultar(cenario, "veicular-agrupados", corpo)

    assert cenario.saldo == SALDO_INICIAL - CUSTO
    assert registro["status"] == "sucesso"


@pytest.mark.parametrize("bloco", ["renainf", "comunicado_venda"])
@pytest.mark.parametrize(
    "valor",
    [None, {}, {"status_retorno": {"codigo": "0", "descricao": "FALHA"}}],
    ids=["ausente", "sem-retorno", "com-falha"],
)
def test_csv_sem_bloco_prometido_devolve_credito(cenario, bloco, valor):
    veicular = {**DADOS_CSV["veicular"], bloco: valor}
    _, registro = consultar(cenario, "csv-completa", {"error": False, "data": {"veicular": veicular}})

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"
    assert "não foi concluída" in registro["erro_mensagem"]
