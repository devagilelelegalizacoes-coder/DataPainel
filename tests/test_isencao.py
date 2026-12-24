"""Administrador e operador não pagam consultas."""

from types import SimpleNamespace

import pytest

from app.pricing import resolver_custo

TIPO = SimpleNamespace(id="nacional", custo_creditos=5, custo_apibrasil_centavos=90)


@pytest.mark.parametrize("is_admin, is_operador", [(1, 0), (0, 1), (1, 1)])
def test_colaborador_nao_paga(is_admin, is_operador):
    user = {"id": 1, "is_admin": is_admin, "is_operador": is_operador, "tipo_profissional": "despachante"}

    assert resolver_custo(user, TIPO) == 0
