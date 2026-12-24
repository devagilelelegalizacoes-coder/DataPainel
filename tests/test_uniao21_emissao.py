"""Emissões pela União 21: cobrança e devolução. A API do fornecedor é sempre simulada.

Precisa de um PostgreSQL descartável: TEST_DATABASE_URL=... python -m pytest
"""

import os

import pytest

from app import database, uniao21_emissao as emissao
from app.credits import SaldoInsuficienteError, get_anexo, get_consulta
from apibrasil.base_nacional_v2 import APIBrasilError, APIBrasilTimeoutError
from apibrasil.uniao21 import Uniao21Service

pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="sem TEST_DATABASE_URL")

TIPO = "uniao21-crv"


class Fornecedor:
    def __init__(self, status="emitido", erro_envio=None, registra=True):
        self.status, self.erro_envio, self.registra = status, erro_envio, registra
        self.itens = [{"id": 1, "titulo": "Código de Segurança", "placa": "ABC1D23"}]  # pedido antigo
        self.envios = 0

    def solicitacoes(self):
        return {"itens": list(self.itens)}

    def emitir(self, servico, corpo):
        self.envios += 1
        if self.registra:
            self.itens.insert(0, {"id": 2, "titulo": "Código de Segurança", "placa": corpo["placas"][0]})
        if self.erro_envio:
            raise self.erro_envio
        return {}

    def documento(self, pedido):
        assert pedido == "2", "nunca o pedido antigo"
        return {"status": self.status, "pdf_pronto": self.status == "emitido", "erro": None,
                "detalhes": {"Placa": "ABC1D23", "Valor debitado": "R$ 5,00"}}

    def documento_pdf(self, pedido):
        return b"%PDF-1.4 teste"


@pytest.fixture
def usuario(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    database.close_pool()
    database.init_db()
    with database.db_session() as conn:
        conn.execute("TRUNCATE consultas, users RESTART IDENTITY CASCADE")
        user_id = conn.execute(
            "INSERT INTO users (name, email, password_hash, credits) VALUES ('x', 'x@x', 'x', 20) RETURNING id"
        ).fetchone()["id"]
    yield user_id
    database.close_pool()


def saldo(user_id):
    with database.db_session() as conn:
        return conn.execute("SELECT credits FROM users WHERE id = %s", (user_id,)).fetchone()["credits"]


def pedir(monkeypatch, user_id, api, custo=10):
    monkeypatch.setattr(emissao, "_servico_api", lambda: api)
    consulta_id = emissao.solicitar(user_id, TIPO, "ABC1D23", None, custo)
    return get_consulta(consulta_id, user_id)


def test_emitido_cobra_e_anexa_pdf(usuario, monkeypatch):
    consulta = pedir(monkeypatch, usuario, Fornecedor())

    assert consulta["status"] == "sucesso"
    assert "Valor debitado" not in consulta["resultado_json"]
    assert get_anexo(consulta["id"])["anexo_nome"] == "ABC1D23.pdf"
    assert saldo(usuario) == 10


@pytest.mark.parametrize("api", [
    Fornecedor(status="erro"),
    Fornecedor(registra=False, erro_envio=APIBrasilError("sem saldo", status_code=402)),
])
def test_erro_ou_recusa_devolve(usuario, monkeypatch, api):
    consulta = pedir(monkeypatch, usuario, api)

    assert consulta["status"] == "erro"
    assert saldo(usuario) == 20
    emissao.atualizar(consulta["id"], api)
    assert saldo(usuario) == 20


def test_tempo_esgotado_nao_devolve_sem_certeza(usuario, monkeypatch):
    api = Fornecedor(registra=False, erro_envio=APIBrasilTimeoutError("tempo", status_code=408))
    consulta = pedir(monkeypatch, usuario, api)
    assert (consulta["status"], saldo(usuario)) == ("processando", 10)

    # Clique duplo: mesmo pedido, sem nova cobrança nem novo envio.
    assert pedir(monkeypatch, usuario, api)["id"] == consulta["id"]
    assert (api.envios, saldo(usuario)) == (1, 10)

    with database.db_session() as conn:
        conn.execute("UPDATE consultas SET created_at = created_at - interval '1 hour'")
    emissao.atualizar(consulta["id"], api)
    assert (get_consulta(consulta["id"], usuario)["status"], saldo(usuario)) == ("erro", 20)


def test_sem_creditos_nao_envia(usuario, monkeypatch):
    api = Fornecedor()
    with pytest.raises(SaldoInsuficienteError):
        pedir(monkeypatch, usuario, api, custo=21)
    assert api.envios == 0


def test_login_refeito_quando_o_token_expira():
    class Resposta:
        def __init__(self, status, corpo):
            self.status_code, self.ok, self.reason, self._corpo = status, status < 400, "", corpo

        def json(self):
            return self._corpo

    class Http:
        def request(self, metodo, url, **kw):
            if url.endswith("/token"):
                return Resposta(200, {"access_token": "novo"})
            if kw["headers"]["Authorization"] == "Bearer novo":
                return Resposta(200, {"saldo": 20})
            return Resposta(401, {})

    api = Uniao21Service("velho", "http://x", http_client=Http(), usuario="u", senha="s")
    assert api.saldo() == {"saldo": 20}
