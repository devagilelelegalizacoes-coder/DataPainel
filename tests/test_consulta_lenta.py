"""Uma consulta lenta não pode travar o site para os outros usuários.

Sobe um servidor uvicorn de verdade e um fornecedor HTTP simulado que só responde quando o teste
libera. O saldo e os registros ficam em memória: nenhum teste chama o fornecedor real nem o banco.

Rodar na raiz do projeto: python -m pytest
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import requests
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from app.consulta_types import ConsultaType
from app.routers import consultas

SALDO_INICIAL = 100
CUSTO = 7
DOCUMENTO = b"%PDF-1.4\n%%EOF\n"  # o envio só aceita PDF ou imagem de verdade
ESPERA_MAXIMA = 5  # segundos; o fornecedor simulado segura a resposta por mais tempo que isso

TIPO = ConsultaType(
    id="nacional",
    nome="Nacional",
    descricao="",
    icone="",
    custo_creditos=CUSTO,
    campo_label="Placa",
    campo_placeholder="",
    disponivel=True,
    documentos_exigidos="RG",
)


@pytest.fixture
def fornecedor(monkeypatch):
    estado = SimpleNamespace(
        chamado=threading.Event(),
        liberar=threading.Event(),
        status=200,
        corpo={"error": False, "data": {"placa": "ABC1D23", "marca": "FIAT"}},
    )

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            estado.chamado.set()
            estado.liberar.wait(ESPERA_MAXIMA * 3)
            conteudo = json.dumps(estado.corpo).encode()
            try:
                self.send_response(estado.status)
                self.send_header("Content-Length", str(len(conteudo)))
                self.end_headers()
                self.wfile.write(conteudo)
            except OSError:
                pass  # o site desistiu de esperar (timeout)

        def log_message(self, *args):
            pass

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    monkeypatch.setenv("APIBRASIL_BEARER_TOKEN", "token-de-teste")
    monkeypatch.setenv("APIBRASIL_BASE_URL", f"http://127.0.0.1:{servidor.server_port}")
    monkeypatch.setenv("APIBRASIL_TIMEOUT", "30")
    yield estado
    estado.liberar.set()
    servidor.shutdown()
    servidor.server_close()


@pytest.fixture
def site(monkeypatch, fornecedor):
    estado = SimpleNamespace(saldo=SALDO_INICIAL, registros=[], documentos=[], url="")
    usuario = {"id": 1, "tipo_profissional": "despachante"}

    def debitar(user_id, valor):
        estado.saldo -= valor

    def estornar(user_id, valor):
        estado.saldo += valor

    def registrar(**campos):
        estado.registros.append(campos)
        return len(estado.registros)

    def renderizar(request, nome, contexto):
        return HTMLResponse(contexto["erro"] or "página de consultas")

    monkeypatch.setattr(consultas, "get_current_user", lambda request: usuario)
    monkeypatch.setattr(consultas, "get_user_by_id", lambda user_id: usuario)
    monkeypatch.setattr(consultas, "get_consulta_type", lambda tipo_id: TIPO)
    monkeypatch.setattr(consultas, "listar_consulta_types", lambda: [])
    monkeypatch.setattr(consultas, "listar_consultas", lambda user_id, limit: [])
    monkeypatch.setattr(consultas, "resolver_custo", lambda user, tipo: CUSTO)
    monkeypatch.setattr(consultas, "resolver_custos", lambda user, tipos: {})
    monkeypatch.setattr(consultas, "debitar_creditos", debitar)
    monkeypatch.setattr(consultas, "estornar_creditos", estornar)
    monkeypatch.setattr(consultas, "registrar_consulta", registrar)
    monkeypatch.setattr(consultas, "salvar_documento_consulta", lambda **campos: estado.documentos.append(campos))
    monkeypatch.setattr(consultas, "templates", SimpleNamespace(TemplateResponse=renderizar))

    app = FastAPI()
    app.include_router(consultas.router)
    servidor = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    limite = time.monotonic() + ESPERA_MAXIMA
    while not servidor.started:
        assert time.monotonic() < limite, "o servidor de teste não subiu"
        time.sleep(0.01)
    porta = servidor.servers[0].sockets[0].getsockname()[1]
    estado.url = f"http://127.0.0.1:{porta}"
    yield estado
    fornecedor.liberar.set()
    servidor.should_exit = True
    thread.join(ESPERA_MAXIMA)


def consultar(site) -> requests.Response:
    return requests.post(
        f"{site.url}/consultas/{TIPO.id}",
        data={"placa": "ABC1D23"},
        files={"documento_1": ("rg.pdf", DOCUMENTO)},
        allow_redirects=False,
        timeout=ESPERA_MAXIMA * 4,
    )


def test_outra_pagina_abre_durante_consulta_lenta(site, fornecedor):
    with ThreadPoolExecutor() as executor:
        consulta = executor.submit(consultar, site)
        try:
            assert fornecedor.chamado.wait(ESPERA_MAXIMA)

            pagina = requests.get(f"{site.url}/consultas", timeout=ESPERA_MAXIMA)

            assert pagina.status_code == 200
            assert not consulta.done()
            assert site.saldo == SALDO_INICIAL - CUSTO  # o débito acontece antes da resposta
            assert site.registros == []
        finally:
            fornecedor.liberar.set()
        resposta = consulta.result()

    assert resposta.status_code == 303
    assert site.saldo == SALDO_INICIAL - CUSTO
    assert [(r["status"], r["custo_creditos"]) for r in site.registros] == [("sucesso", CUSTO)]
    assert [d["tamanho_original"] for d in site.documentos] == [len(DOCUMENTO)]


def test_erro_do_fornecedor_devolve_credito(site, fornecedor):
    fornecedor.status = 500
    fornecedor.corpo = {"message": "Falhou"}
    fornecedor.liberar.set()

    resposta = consultar(site)

    assert "créditos estornados" in resposta.text
    assert site.saldo == SALDO_INICIAL
    assert [(r["status"], r["custo_creditos"]) for r in site.registros] == [("erro", 0)]


def test_fornecedor_que_nao_responde_devolve_credito(site, monkeypatch):
    monkeypatch.setenv("APIBRASIL_TIMEOUT", "1")

    resposta = consultar(site)

    assert "créditos estornados" in resposta.text
    assert site.saldo == SALDO_INICIAL
    assert [(r["status"], r["custo_creditos"]) for r in site.registros] == [("erro", 0)]
