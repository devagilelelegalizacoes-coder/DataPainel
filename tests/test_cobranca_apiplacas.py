"""Cobrança das consultas da API Placas: erro devolve o crédito, sucesso cobra.

Usa o mesmo cenário simulado de test_cobranca_apibrasil: nenhuma chamada ao fornecedor.
"""

import pytest

from apibrasil.apiplacas import BLOCOS_ESPERADOS, ROTAS
from tests.test_cobranca_apibrasil import CUSTO, SALDO_INICIAL, cenario, consultar  # noqa: F401



def blocos(tipo_id):
    return {nome: {"valor": "teste"} for nome in BLOCOS_ESPERADOS[tipo_id]}


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("APIPLACAS_TOKEN", "token-de-teste")


@pytest.mark.parametrize("tipo_id", sorted(ROTAS))
def test_sucesso_cobra(cenario, tipo_id):
    _, registro = consultar(cenario, tipo_id, {"error": False, **blocos(tipo_id)})

    assert cenario.saldo == SALDO_INICIAL - CUSTO
    assert registro["status"] == "sucesso"


@pytest.mark.parametrize("tipo_id", sorted(ROTAS))
@pytest.mark.parametrize(
    "status, corpo",
    [
        (200, {"error": True, "message": "Falhou"}),
        (200, {"error": False, "basico": {"error": True}}),
        (200, {"error": False, "message": "ok"}),
        (200, b"<html>erro</html>"),
        (401, {"codigo": "token_invalido"}),
        (402, {"codigo": "saldo_insuficiente"}),
        (404, {"codigo": "placa_nao_encontrada"}),
        (500, b""),
    ],
)
def test_erro_devolve_credito(cenario, tipo_id, status, corpo):
    _, registro = consultar(cenario, tipo_id, corpo, status=status)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"
    assert registro["custo_creditos"] == 0


@pytest.mark.parametrize("tipo_id", sorted(t for t, b in BLOCOS_ESPERADOS.items() if len(b) > 1))
def test_bloco_faltando_devolve_credito(cenario, tipo_id):
    corpo = {"error": False, **blocos(tipo_id)}
    del corpo[BLOCOS_ESPERADOS[tipo_id][-1]]
    _, registro = consultar(cenario, tipo_id, corpo)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"


@pytest.mark.parametrize(
    "codigo, mensagem",
    [("not_found", "rota da API Placas"), ("placa_nao_encontrada", "Nenhum registro")],
)
def test_404_distingue_rota_de_placa(cenario, codigo, mensagem):
    _, registro = consultar(cenario, "apiplacas-basico", {"error": True, "codigo": codigo}, status=404)

    assert mensagem in registro["erro_mensagem"]
