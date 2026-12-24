"""Cobrança do orçamento veicular: só placa nova paga, e erro devolve o crédito.

Precisa de um PostgreSQL descartável (as tabelas são apagadas). Sem TEST_DATABASE_URL, os testes são pulados:
    TEST_DATABASE_URL=postgresql://usuario@host/banco_de_teste python -m pytest
A API paga é sempre simulada.
"""

import os

import pytest
from starlette.requests import Request

from apibrasil.consulta_facil import ConsultaFacilError
from app import database, orcamento
from app.auth import get_user_by_id
from app.credits import SaldoInsuficienteError
from app.routers import orcamento as rotas
from test_orcamento_regras import ApiSimulada

pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="sem TEST_DATABASE_URL")

PRECO = 5


@pytest.fixture
def usuario(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.delenv("APIPLACAS_TOKEN", raising=False)
    database.close_pool()
    database.init_db()
    with database.db_session() as conn:
        conn.execute("TRUNCATE orcamentos, placas_identificacao, users RESTART IDENTITY CASCADE")

    def criar_usuario(creditos=20):
        with database.db_session() as conn:
            return conn.execute(
                "INSERT INTO users (name, email, password_hash, credits) VALUES ('x', %s, 'x', %s) RETURNING id",
                (os.urandom(8).hex(), creditos),
            ).fetchone()["id"]

    yield criar_usuario
    database.close_pool()


def saldo(user_id):
    with database.db_session() as conn:
        return conn.execute("SELECT credits FROM users WHERE id = %s", (user_id,)).fetchone()["credits"]


def executar(orc_id, monkeypatch, api):
    monkeypatch.setattr(orcamento.ConsultaFacilClient, "from_env", classmethod(lambda cls: api))
    orcamento._rodar(orc_id)
    return orcamento.buscar(orc_id)


def pedir(user_id, placa="ABC1D23"):
    return orcamento.criar(user_id, placa, None, None, None, custo_creditos=PRECO)


def test_placa_nova_cobra_e_repetida_nao(usuario, monkeypatch):
    primeiro, segundo = usuario(), usuario()

    orc_id, _ = pedir(primeiro)
    assert executar(orc_id, monkeypatch, ApiSimulada())["status"] == "concluido"
    assert saldo(primeiro) == 15

    pedir(primeiro)
    pedir(segundo)
    assert (saldo(primeiro), saldo(segundo)) == (15, 20)


def test_duplo_envio_cobra_uma_vez(usuario):
    user_id = usuario()

    assert pedir(user_id)[0] == pedir(user_id)[0]
    assert saldo(user_id) == 15


def test_sem_saldo_nao_cria_orcamento(usuario):
    user_id = usuario(creditos=PRECO - 1)

    with pytest.raises(SaldoInsuficienteError):
        pedir(user_id)
    assert orcamento.listar(user_id) == []


def test_sem_nenhuma_fonte_devolve_e_placa_continua_nova(usuario, monkeypatch):
    class ApiForaDoAr(ApiSimulada):
        def cadastro(self, *args):
            raise orcamento_erro()

        nada_consta = ipva = multas_detran = grm = grt = cadastro

    def orcamento_erro():
        from apibrasil.consulta_facil import ConsultaFacilError

        return ConsultaFacilError("fora do ar", 500)

    user_id = usuario()
    orc_id, _ = pedir(user_id)

    assert executar(orc_id, monkeypatch, ApiForaDoAr())["status"] == "erro"
    assert saldo(user_id) == 20
    assert orcamento.placa_nova("ABC1D23")


def test_reinicio_devolve_uma_vez(usuario):
    user_id = usuario()
    pedir(user_id)

    orcamento.marcar_interrompidos()
    orcamento.marcar_interrompidos()

    assert saldo(user_id) == 20


def test_sem_renavam_devolve_e_cobra_ao_continuar(usuario, monkeypatch):
    class ApiSemRenavam(ApiSimulada):
        def completa(self, placa):
            return {}

    user_id = usuario()
    orc_id, _ = pedir(user_id)
    assert executar(orc_id, monkeypatch, ApiSemRenavam())["status"] == "aguardando_renavam"
    assert saldo(user_id) == 20

    assert orcamento.reiniciar(orc_id, user_id, "00123456789", None, None, custo_creditos=PRECO)
    assert saldo(user_id) == 15
    assert not orcamento.reiniciar(orc_id, user_id, "00123456789", None, None, custo_creditos=PRECO)
    assert saldo(user_id) == 15


def test_tela_abre_quando_a_identificacao_falha(usuario, monkeypatch):
    class ApiSemIdentificacao(ApiSimulada):
        def completa(self, placa):
            raise ConsultaFacilError("Falha de autenticação na API de consultas", 401)

    user_id = usuario()
    orc_id, _ = pedir(user_id)
    assert executar(orc_id, monkeypatch, ApiSemIdentificacao())["status"] == "aguardando_renavam"

    user = get_user_by_id(user_id)
    monkeypatch.setattr(rotas, "get_current_user", lambda request: user)
    pedido = Request({"type": "http", "method": "GET", "path": f"/orcamento/{orc_id}", "headers": [], "query_string": b""})
    tela = rotas.orcamento_detalhe(pedido, orc_id).body.decode()

    assert "Informe o Renavam" in tela
    assert "Falha de autenticação na API de consultas" in tela
