"""Integração com a União 21.

Autenticação: cabeçalho `Authorization: Bearer <token>` em todas as rotas.
Configuração (.env):
  UNIAO21_BASE_URL   obrigatório. Host: https://chatwoot-apiconsultas.we8hux.easypanel.host
                     (API "CONSULTA FACIL VEICULAR DESPACHANTE 2.0"; os caminhos já trazem /uniao21)
  UNIAO21_TOKEN      opcional. Access token fixo. Ele expira: sem ele, ou quando a API responde 401,
                     o login é feito em POST {BASE_URL}/token com CONSULTA_API_USER e
                     CONSULTA_API_PASSWORD (as mesmas credenciais do orçamento).
  UNIAO21_TIMEOUT    opcional, segundos (padrão 30)

Corpos (schemas do OpenAPI da API):
  recarga:  {"cpf_cnpj": str, "valor": number}  (valor mínimo R$ 20,00)
  emitir:   {"placas": [str], "renavam": str|null, "chassi": str|null}
  consultar:{"parametro": str}  (placa ou o parâmetro que o serviço pede)

Rotas (método e função conforme a documentação recebida):
  GET  /uniao21/saldo
  GET  /uniao21/financeiro
  GET  /uniao21/servicos
  POST /uniao21/recarga
  GET  /uniao21/recarga/{pagamento_id}
  GET  /uniao21/recarga/{pagamento_id}/qr
  POST /uniao21/emitir/{servico}                 (debita saldo)
  GET  /uniao21/solicitacoes
  GET  /uniao21/documentos/{doc_id}
  GET  /uniao21/documentos/{doc_id}/pdf
  POST /uniao21/consultar/{servico}
  GET  /uniao21/consultas/{consulta_id}
  GET  /uniao21/historico

Os corpos de POST (recarga, emitir, consultar) são repassados como recebidos; os campos estão
descritos acima, conforme o OpenAPI do host.
"""

from __future__ import annotations

import os
from typing import Any, Optional
from urllib.parse import quote

import requests

from apibrasil.base_nacional_v2 import APIBrasilError, APIBrasilTimeoutError

TIMEOUT_PADRAO = 30


class Uniao21Service:
    def __init__(
        self,
        token: str,
        base_url: str,
        timeout: int = TIMEOUT_PADRAO,
        http_client: Optional[requests.Session] = None,
        usuario: Optional[str] = None,
        senha: Optional[str] = None,
    ) -> None:
        self._usuario = usuario
        self._senha = senha
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        # Sessão comum de propósito: a sessão da APIBrasil grava o campo `balance` como saldo
        # da APIBrasil, e as respostas da União 21 não podem alterar esse saldo.
        self._http = http_client or requests.Session()

    @classmethod
    def from_env(cls) -> "Uniao21Service":
        token = os.getenv("UNIAO21_TOKEN")
        usuario = os.getenv("CONSULTA_API_USER")
        senha = os.getenv("CONSULTA_API_PASSWORD")
        if not token and not (usuario and senha):
            raise RuntimeError("Configure CONSULTA_API_USER e CONSULTA_API_PASSWORD (ou UNIAO21_TOKEN) no .env")
        base_url = os.getenv("UNIAO21_BASE_URL")
        if not base_url:
            raise RuntimeError("UNIAO21_BASE_URL não configurado no ambiente (.env)")
        return cls(
            token=token,
            base_url=base_url,
            timeout=int(os.getenv("UNIAO21_TIMEOUT", TIMEOUT_PADRAO)),
            usuario=usuario,
            senha=senha,
        )

    # ---------- transporte ----------

    def _login(self) -> None:
        try:
            response = self._http.request(
                "POST",
                f"{self._base_url}/token",
                data={"grant_type": "password", "username": self._usuario, "password": self._senha},
                headers={"Accept": "application/json"},
                timeout=self._timeout,
            )
            token = response.json().get("access_token") if response.ok else None
        except (requests.RequestException, ValueError, AttributeError) as exc:
            raise APIBrasilError("Falha no login da União 21", status_code=0) from exc
        if not token:
            raise APIBrasilError("Serviço indisponível: login da União 21 recusado", status_code=401)
        self._token = token

    def _enviar(self, metodo: str, caminho: str, corpo: Any = None) -> requests.Response:
        pode_logar = bool(self._usuario and self._senha)
        if not self._token and pode_logar:
            self._login()
        response = self._enviar_uma_vez(metodo, caminho, corpo)
        if response.status_code == 401 and pode_logar:
            # 401 significa que nada foi executado, então repetir não cobra duas vezes.
            self._login()
            response = self._enviar_uma_vez(metodo, caminho, corpo)
        return response

    def _enviar_uma_vez(self, metodo: str, caminho: str, corpo: Any) -> requests.Response:
        url = f"{self._base_url}{caminho}"
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if corpo is not None:
            headers["Content-Type"] = "application/json"
        try:
            return self._http.request(
                metodo, url, json=corpo, headers=headers, timeout=self._timeout
            )
        except requests.Timeout as exc:
            raise APIBrasilTimeoutError("Tempo esgotado ao consultar a União 21", status_code=408) from exc
        except requests.RequestException as exc:
            raise APIBrasilError(f"Falha de conexão com a União 21: {exc}", status_code=0) from exc

    @staticmethod
    def _tratar_resposta(response: requests.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            body = {}

        if not response.ok:
            mensagem = None
            codigo = None
            if isinstance(body, dict):
                mensagem = body.get("message") or body.get("detail") or body.get("error")
                codigo = body.get("code") or body.get("error_code")
            if response.status_code == 402 or codigo == "saldo_insuficiente":
                raise APIBrasilError("Saldo insuficiente na União 21", status_code=402, error_code=codigo)
            if response.status_code == 401:
                # Problema de configuração do sistema (token), não do cliente.
                raise APIBrasilError(
                    "Serviço indisponível: credencial da União 21 inválida",
                    status_code=401,
                    error_code=codigo,
                )
            raise APIBrasilError(
                str(mensagem or response.reason or "Erro na União 21"),
                status_code=response.status_code,
                error_code=codigo,
            )

        return body if isinstance(body, dict) else {"data": body}

    def _json(self, metodo: str, caminho: str, corpo: Any = None) -> dict:
        return self._tratar_resposta(self._enviar(metodo, caminho, corpo))

    @staticmethod
    def _seg(valor: Any) -> str:
        """Escapa um segmento de caminho (IDs e nomes de serviço)."""
        return quote(str(valor), safe="")

    # ---------- conta e financeiro ----------

    def saldo(self) -> dict:
        return self._json("GET", "/uniao21/saldo")

    def financeiro(self) -> dict:
        return self._json("GET", "/uniao21/financeiro")

    def historico(self) -> dict:
        return self._json("GET", "/uniao21/historico")

    def servicos(self) -> dict:
        return self._json("GET", "/uniao21/servicos")

    # ---------- recarga ----------

    def criar_recarga(self, dados: dict) -> dict:
        return self._json("POST", "/uniao21/recarga", dados)

    def status_recarga(self, pagamento_id: str) -> dict:
        return self._json("GET", f"/uniao21/recarga/{self._seg(pagamento_id)}")

    def qr_recarga(self, pagamento_id: str) -> dict:
        return self._json("GET", f"/uniao21/recarga/{self._seg(pagamento_id)}/qr")

    # ---------- emissão de documentos ----------

    def emitir(self, servico: str, dados: dict) -> dict:
        """Emite um documento e debita o saldo da conta."""
        return self._json("POST", f"/uniao21/emitir/{self._seg(servico)}", dados)

    def solicitacoes(self) -> dict:
        return self._json("GET", "/uniao21/solicitacoes")

    def documento(self, doc_id: str) -> dict:
        return self._json("GET", f"/uniao21/documentos/{self._seg(doc_id)}")

    def documento_pdf(self, doc_id: str) -> bytes:
        response = self._enviar("GET", f"/uniao21/documentos/{self._seg(doc_id)}/pdf")
        if not response.ok:
            self._tratar_resposta(response)  # levanta APIBrasilError com a mensagem da API
        return response.content

    # ---------- consultas ----------

    def consultar(self, servico: str, dados: dict) -> dict:
        return self._json("POST", f"/uniao21/consultar/{self._seg(servico)}", dados)

    def resultado_consulta(self, consulta_id: str) -> dict:
        return self._json("GET", f"/uniao21/consultas/{self._seg(consulta_id)}")
