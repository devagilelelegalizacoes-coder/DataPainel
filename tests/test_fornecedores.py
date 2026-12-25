"""Fornecedores cadastrados pelo painel, consultas genéricas e exclusão de cards."""

import json
import os

import pytest
import requests

from app import database, fornecedores
from app.consulta_types import (
    alternar_disponibilidade,
    arquivar_consulta_type,
    criar_consulta_type,
    definir_integracao,
    get_consulta_type,
    listar_consulta_types,
    restaurar_consulta_type,
)
from app.pricing import definir_preco_segmento, listar_precos_segmento
from app.routers import consultas as rota
from apibrasil.base_nacional_v2 import APIBrasilError
from apibrasil.generico import ConsultaGenericaService, interpretar

CHAVE = "chave-secreta-123"


class Resposta:
    def __init__(self, corpo, status=200):
        self.status_code = status
        self._corpo = corpo

    def json(self):
        if self._corpo is None:
            raise ValueError
        return self._corpo


class Http:
    def __init__(self, resposta=None, erro=None):
        self.resposta, self.erro, self.chamada = resposta, erro, None

    def _chamar(self, metodo, url, **opcoes):
        self.chamada = (metodo, url, opcoes)
        if self.erro:
            raise self.erro
        return self.resposta

    def get(self, url, **opcoes):
        return self._chamar("GET", url, **opcoes)

    def post(self, url, **opcoes):
        return self._chamar("POST", url, **opcoes)


def servico(http, auth="bearer", nome=""):
    return ConsultaGenericaService("https://api.exemplo.com/v1", auth, nome, CHAVE, 30, http_client=http)


def test_post_no_padrao_apibrasil():
    http = Http(Resposta({"error": False, "data": {"marca": "VW"}, "balance": "10"}))

    resultado = servico(http).consultar("POST", "/consulta", "meu-codigo", "", "ABC1D23")

    metodo, url, opcoes = http.chamada
    assert (metodo, url) == ("POST", "https://api.exemplo.com/v1/consulta")
    assert opcoes["json"] == {"tipo": "meu-codigo", "placa": "ABC1D23", "homolog": False}
    assert opcoes["headers"]["Authorization"] == f"Bearer {CHAVE}"
    assert opcoes["allow_redirects"] is False
    assert "balance" not in resultado


def test_get_coloca_o_valor_no_caminho_e_a_chave_no_parametro():
    http = Http(Resposta({"dados": {"x": 1}}))

    servico(http, "query", "token").consultar("GET", "/basico/{placa}", "", "", "AB 1/2")

    _, url, opcoes = http.chamada
    assert url == "https://api.exemplo.com/v1/basico/AB%201%2F2"
    assert opcoes["params"] == {"token": CHAVE}


def test_corpo_personalizado_nao_permite_injetar_campos():
    http = Http(Resposta({"data": {"x": 1}}))

    servico(http).consultar("POST", "/c", "", '{"q": {"placa": "{placa}"}}', 'A","x":"1')

    assert http.chamada[2]["json"] == {"q": {"placa": 'A","x":"1'}}


@pytest.mark.parametrize(
    "corpo, status",
    [
        ({"error": True, "message": "placa não encontrada"}, 200),
        ({"error": "falhou", "data": {"a": 1}}, 200),
        ({"success": False, "data": {"a": 1}}, 200),
        ({"data": {"bloco": {"error": True}}}, 200),
        ({"data": None}, 200),
        ({"message": "ok"}, 200),
        ({"data": {"a": 1}}, 302),
        ({"message": "sem saldo"}, 402),
        ("texto", 200),
        (None, 200),
    ],
)
def test_resposta_sem_resultado_vira_erro(corpo, status):
    with pytest.raises(APIBrasilError):
        interpretar(Resposta(corpo, status), CHAVE)


def test_chave_devolvida_pelo_fornecedor_e_escondida():
    resultado = interpretar(Resposta({"data": {"eco": f"Bearer {CHAVE}"}}), CHAVE)

    assert CHAVE not in json.dumps(resultado)


def test_falha_de_conexao_nao_expoe_a_url():
    http = Http(erro=requests.ConnectionError(f"https://api.exemplo.com/?token={CHAVE}"))

    with pytest.raises(APIBrasilError) as exc:
        servico(http, "query", "token").consultar("GET", "/{placa}", "", "", "ABC1234")

    assert CHAVE not in str(exc.value)


@pytest.mark.parametrize(
    "url",
    ["http://api.exemplo.com", "https://127.0.0.1", "https://10.0.0.5/v1", "https://u:s@8.8.8.8", "https://8.8.8.8/?a=1"],
)
def test_endereco_inseguro_recusado(url):
    with pytest.raises(fornecedores.ConfiguracaoInvalida):
        fornecedores.validar_base_url(url)


com_banco = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requer TEST_DATABASE_URL")


@pytest.fixture
def banco(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("SESSION_SECRET_KEY", "segredo-de-teste")
    database.close_pool()
    database.init_db()
    limpar = "TRUNCATE consultas, users, precos_segmento, tipos_consulta, fornecedores RESTART IDENTITY CASCADE"
    with database.db_session() as conn:
        conn.execute(limpar)
    database.init_db()
    yield
    with database.db_session() as conn:
        conn.execute(limpar)
    database.init_db()
    database.close_pool()


def cadastrar(chave=CHAVE, url="https://8.8.8.8/v1", fornecedor_id=None):
    fornecedores.salvar_fornecedor(fornecedor_id, "Fornecedor X", url, "bearer", "", chave, 30)
    return fornecedores.listar_fornecedores()[0]["id"]


def nova_consulta():
    fornecedor_id = cadastrar()
    criar_consulta_type("nova", "Nova", "", "🔍", 7, disponivel=True)
    definir_integracao("nova", fornecedor_id, "POST", "/consulta", "codigo-x", "")
    return get_consulta_type("nova")


@com_banco
def test_chave_cifrada_e_nao_listada(banco):
    fornecedor_id = cadastrar()

    guardado = fornecedores.get_fornecedor(fornecedor_id)["token_cifrado"]
    assert CHAVE not in guardado
    assert fornecedores.decifrar(guardado) == CHAVE
    assert "token_cifrado" not in fornecedores.listar_fornecedores()[0]


@com_banco
def test_mudar_endereco_exige_a_chave_de_novo(banco):
    fornecedor_id = cadastrar()

    with pytest.raises(fornecedores.ConfiguracaoInvalida):
        cadastrar(chave="", url="https://1.1.1.1", fornecedor_id=fornecedor_id)
    cadastrar(chave="", fornecedor_id=fornecedor_id)
    assert fornecedores.decifrar(fornecedores.get_fornecedor(fornecedor_id)["token_cifrado"]) == CHAVE


def usuario_com(creditos):
    with database.db_session() as conn:
        return conn.execute(
            "INSERT INTO users (name, email, password_hash, credits) VALUES ('x', 'x@x', 'x', %s) RETURNING id",
            (creditos,),
        ).fetchone()["id"]


def saldo(user_id):
    with database.db_session() as conn:
        return conn.execute("SELECT credits FROM users WHERE id = %s", (user_id,)).fetchone()["credits"]


@com_banco
@pytest.mark.parametrize(
    "resposta, cobrado", [(Resposta({"data": {"marca": "VW"}}), 7), (Resposta({"error": True}), 0)]
)
def test_cobranca_da_consulta_criada_pelo_painel(banco, monkeypatch, resposta, cobrado):
    nova_consulta()
    user_id = usuario_com(20)
    monkeypatch.setattr(rota, "get_current_user", lambda request: rota.get_user_by_id(user_id))
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **opcoes: resposta)
    monkeypatch.setattr(rota.templates, "TemplateResponse", lambda *a, **k: None)

    rota._processar_consulta(None, "nova", "abc-1d23", [])

    assert saldo(user_id) == 20 - cobrado


@com_banco
def test_placa_invalida_e_fornecedor_desligado_nao_cobram(banco, monkeypatch):
    tipo = nova_consulta()
    user_id = usuario_com(20)
    vistos = []
    monkeypatch.setattr(rota, "get_current_user", lambda request: rota.get_user_by_id(user_id))
    monkeypatch.setattr(requests.Session, "post", lambda *a, **k: pytest.fail("não deveria chamar"))
    monkeypatch.setattr(rota.templates, "TemplateResponse", lambda r, n, c: vistos.append(c["erro"]))

    rota._processar_consulta(None, "nova", "zzz", [])
    fornecedores.alternar_fornecedor(tipo.fornecedor_id)
    rota._processar_consulta(None, "nova", "ABC1D23", [])

    assert saldo(user_id) == 20
    assert all("Nenhum crédito foi cobrado" in erro for erro in vistos) and len(vistos) == 2


@com_banco
def test_excluir_com_preco_especial_arquiva_e_nao_volta_no_reinicio(banco):
    definir_preco_segmento("despachante", "nacional", 3)

    arquivar_consulta_type("nacional")
    database.init_db()

    assert "nacional" not in [t.id for t in listar_consulta_types()]
    assert listar_precos_segmento() == []
    restaurar_consulta_type("nacional")
    assert get_consulta_type("nacional").disponivel is False
    assert len(listar_precos_segmento()) == 1


@com_banco
def test_reinicio_nao_reativa_o_que_o_admin_desativou(banco):
    ids = ["leilao", "score-veicular", "codigo-seguranca-atpve", "codigo-seguranca-crlv"]
    for tipo_id in ids:
        assert get_consulta_type(tipo_id).disponivel  # instalação nova continua como antes
        alternar_disponibilidade(tipo_id)

    database.init_db()

    assert not any(get_consulta_type(tipo_id).disponivel for tipo_id in ids)
