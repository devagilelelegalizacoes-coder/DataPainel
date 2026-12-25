"""API para despachantes: chaves, cobrança igual à do site e repetição sem cobrar duas vezes."""

import os

import pytest
from fastapi.testclient import TestClient

from app import api_chaves, database
from app.consulta_types import alternar_disponibilidade, get_consulta_type
from app.routers import consultas as rota
from apibrasil.base_nacional_v2 import APIBrasilError


@pytest.fixture
def banco(monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("defina TEST_DATABASE_URL para os testes com PostgreSQL")
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("SESSION_SECRET_KEY", "segredo-de-teste")
    database.close_pool()
    database.init_db()
    with database.db_session() as conn:
        conn.execute("TRUNCATE consultas, users, precos_segmento, tipos_consulta, fornecedores RESTART IDENTITY CASCADE")
    database.init_db()
    yield
    database.close_pool()


def _usuario(email, creditos=100, status="aprovado", admin=0):
    with database.db_session() as conn:
        return conn.execute(
            "INSERT INTO users (name, email, password_hash, credits, status, is_admin, tipo_profissional) "
            "VALUES (%s, %s, 'x', %s, %s, %s, 'despachante') RETURNING id",
            (email, email, creditos, status, admin),
        ).fetchone()["id"]


def _creditos(user_id):
    with database.db_session() as conn:
        return conn.execute("SELECT credits FROM users WHERE id = %s", (user_id,)).fetchone()["credits"]


@pytest.fixture
def cliente(banco, monkeypatch):
    from app.main import app

    chamadas = []

    def fornecedor(tipo_id, valor):
        chamadas.append((tipo_id, valor))
        if valor == "ERR0R00":
            raise APIBrasilError("Placa não encontrada", status_code=404)
        return {"data": {"marca": "VW", "cpf": "12345678901", "balance": "9"}}

    monkeypatch.setattr(rota, "_executar_consulta", fornecedor)
    monkeypatch.setattr(rota, "_sem_saldo_fornecedor", lambda tipo: False)
    if not get_consulta_type("nacional").disponivel:
        alternar_disponibilidade("nacional")

    admin = _usuario("admin@x.com", admin=1)
    user = _usuario("despachante@x.com")
    chave = api_chaves.criar_chave(user, "teste", admin)
    http = TestClient(app)
    http.headers["Authorization"] = f"Bearer {chave}"
    return http, user, chave, chamadas


def _consultar(http, valor="ABC1D23", **headers):
    return http.post("/api/v1/consultas", json={"tipo": "nacional", "valor": valor}, headers=headers)


def test_consulta_cobra_o_mesmo_do_site_e_oculta_dados(cliente):
    http, user, chave, _ = cliente

    resposta = _consultar(http, "abc-1d23")

    assert resposta.status_code == 201, resposta.text
    corpo = resposta.json()
    preco = get_consulta_type("nacional").custo_creditos
    assert (corpo["status"], corpo["valor"], corpo["creditos_cobrados"]) == ("sucesso", "ABC1D23", preco)
    assert corpo["resultado"]["data"] == {"marca": "VW", "cpf": "***.***.***-01"}
    assert _creditos(user) == 100 - preco
    assert http.get("/api/v1/saldo").json()["creditos"] == 100 - preco
    assert http.get(f"/api/v1/consultas/{corpo['id']}/pdf").content.startswith(b"%PDF")
    registro = api_chaves.listar_chaves()[0]
    assert (registro["consultas"], registro["creditos_usados"]) == (1, preco)
    with database.db_session() as conn:
        assert chave not in str(conn.execute("SELECT * FROM api_chaves").fetchall())


def test_erro_do_fornecedor_estorna_e_libera_a_referencia(cliente):
    http, user, _, chamadas = cliente

    for _ in range(2):
        resposta = _consultar(http, "ERR0R00", **{"Idempotency-Key": "p1"})
        assert resposta.status_code == 502
        assert resposta.json()["consulta_id"]

    assert len(chamadas) == 2
    assert _creditos(user) == 100


def test_repetir_o_pedido_nao_cobra_de_novo(cliente):
    http, user, _, chamadas = cliente

    primeira = _consultar(http, **{"Idempotency-Key": "p1"})
    segunda = _consultar(http, **{"Idempotency-Key": "p1"})
    outra_placa = _consultar(http, "XYZ1234", **{"Idempotency-Key": "p1"})

    assert (primeira.status_code, segunda.status_code, outra_placa.status_code) == (201, 200, 422)
    assert primeira.json()["id"] == segunda.json()["id"]
    assert len(chamadas) == 1
    assert _creditos(user) == 100 - primeira.json()["creditos_cobrados"]


def test_sem_saldo_e_placa_invalida_nao_chamam_o_fornecedor(cliente):
    http, user, _, chamadas = cliente
    assert _consultar(http, "123").status_code == 422
    with database.db_session() as conn:
        conn.execute("UPDATE users SET credits = 0 WHERE id = %s", (user,))

    assert _consultar(http).status_code == 402
    assert chamadas == []


def test_chave_revogada_ou_cadastro_bloqueado_nao_entram(cliente):
    http, user, _, _ = cliente
    assert http.get("/api/v1/saldo", headers={"Authorization": "Bearer dp_errada"}).status_code == 401

    with database.db_session() as conn:
        conn.execute("UPDATE users SET status = 'rejeitado' WHERE id = %s", (user,))
    assert http.get("/api/v1/saldo").status_code == 401

    with database.db_session() as conn:
        conn.execute("UPDATE users SET status = 'aprovado' WHERE id = %s", (user,))
    api_chaves.revogar_chave(api_chaves.listar_chaves()[0]["id"])
    assert _consultar(http).status_code == 401


def test_cliente_nao_ve_consulta_de_outro(cliente):
    http, _, _, _ = cliente
    consulta_id = _consultar(http).json()["id"]
    outro = _usuario("outro@x.com")
    chave = api_chaves.criar_chave(outro, "", outro)

    resposta = http.get(f"/api/v1/consultas/{consulta_id}", headers={"Authorization": f"Bearer {chave}"})

    assert resposta.status_code == 404


def test_paginas_do_painel(cliente):
    http, _, _, _ = cliente
    assert http.get("/api/documentacao").status_code == 200
    assert http.get("/admin/api", follow_redirects=False).status_code == 303
