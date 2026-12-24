"""Cobrança das consultas da API Placas: erro devolve o crédito, sucesso cobra.

Usa o mesmo cenário simulado de test_cobranca_apibrasil: nenhuma chamada ao fornecedor.
"""

import pytest

from apibrasil.apiplacas import ROTAS
from tests.test_cobranca_apibrasil import CUSTO, SALDO_INICIAL, cenario, consultar  # noqa: F401

BLOCOS = {"basico": {"placa": "ABC1D23", "marca": "FIAT"}}


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("APIPLACAS_TOKEN", "token-de-teste")


@pytest.mark.parametrize("tipo_id", sorted(ROTAS))
def test_sucesso_cobra(cenario, tipo_id):
    _, registro = consultar(cenario, tipo_id, {"error": False, **BLOCOS})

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
        (401, {"code": "token_invalido"}),
        (402, {"code": "saldo_insuficiente"}),
        (404, {"code": "placa_nao_encontrada"}),
        (500, b""),
    ],
)
def test_erro_devolve_credito(cenario, tipo_id, status, corpo):
    _, registro = consultar(cenario, tipo_id, corpo, status=status)

    assert cenario.saldo == SALDO_INICIAL
    assert registro["status"] == "erro"
    assert registro["custo_creditos"] == 0
