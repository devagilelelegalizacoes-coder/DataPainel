"""Cliente da API de consultas veiculares (host chatwoot-apiconsultas, "CONSULTA FACIL VEICULAR DESPACHANTE").

Login: POST /token (formulário: grant_type=password, username, password) -> access_token.
Demais chamadas: "Authorization: Bearer <token>".

Um resultado só vale quando o HTTP é 200 e o campo `status` da resposta é "success".
Qualquer outro caso levanta ConsultaFacilError. O token é renovado uma vez se a API responder 401.

Configuração (.env):
  CONSULTA_API_USER, CONSULTA_API_PASSWORD   obrigatórias
  CONSULTA_API_BASE_URL                      opcional (padrão: host acima)

Chamadas pagas: /placas-v3/completa/{placa}. As demais são cobradas pela própria API conforme o serviço.
"""

from __future__ import annotations

import os
from typing import Any, Optional
from urllib.parse import quote

import requests

BASE_URL_PADRAO = "https://chatwoot-apiconsultas.we8hux.easypanel.host"

# Tempo limite por etapa, em segundos (conforme a especificação de cada serviço).
TIMEOUTS = {
    "completa": 60,
    "placa": 60,
    "descobrir_cpf": 90,
    "cadastro": 120,
    "nada_consta": 90,
    "ipva": 120,
    "multas": 120,
    "grm": 200,
    "grt": 200,
}


class ConsultaFacilError(Exception):
    def __init__(self, message: str, status_code: int = 0) -> None:
        self.message = message
        self.status_code = status_code
        super().__init__(f"[{status_code}] {message}")


def _json(response: requests.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {}


class ConsultaFacilClient:
    def __init__(
        self,
        base_url: str,
        usuario: str,
        senha: str,
        http_client: Optional[requests.Session] = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._usuario = usuario
        self._senha = senha
        self._http = http_client or requests.Session()
        self._token: Optional[str] = None

    @classmethod
    def from_env(cls) -> "ConsultaFacilClient":
        usuario = os.getenv("CONSULTA_API_USER")
        senha = os.getenv("CONSULTA_API_PASSWORD")
        if not usuario or not senha:
            raise RuntimeError("CONSULTA_API_USER e CONSULTA_API_PASSWORD não configurados no ambiente (.env)")
        return cls(os.getenv("CONSULTA_API_BASE_URL", BASE_URL_PADRAO), usuario, senha)

    # ---------- transporte ----------

    def _login(self) -> None:
        try:
            response = self._http.post(
                f"{self._base}/token",
                data={"grant_type": "password", "username": self._usuario, "password": self._senha},
                headers={"Accept": "application/json"},
                timeout=30,
            )
        except requests.RequestException as exc:
            raise ConsultaFacilError("Falha de conexão no login da API de consultas", 0) from exc
        body = _json(response)
        token = body.get("access_token") if isinstance(body, dict) else None
        if response.status_code != 200 or not token:
            raise ConsultaFacilError("Falha de autenticação na API de consultas", response.status_code)
        self._token = token

    def _get(self, caminho: str, timeout: int, params: Optional[dict] = None, _tentou: bool = False) -> Any:
        if not self._token:
            self._login()
        try:
            response = self._http.get(
                f"{self._base}{caminho}",
                params=params,
                headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"},
                timeout=timeout,
            )
        except requests.Timeout as exc:
            raise ConsultaFacilError("Tempo esgotado na API de consultas", 408) from exc
        except requests.RequestException as exc:
            raise ConsultaFacilError("Falha de conexão com a API de consultas", 0) from exc

        if response.status_code == 401 and not _tentou:
            self._token = None
            return self._get(caminho, timeout, params, _tentou=True)

        body = _json(response)
        if response.status_code != 200 or not isinstance(body, dict) or body.get("status") != "success":
            mensagem = body.get("message") or body.get("detail") if isinstance(body, dict) else None
            raise ConsultaFacilError(
                str(mensagem or f"Consulta não concluída (HTTP {response.status_code})"),
                response.status_code,
            )
        return body.get("data")

    # ---------- serviços ----------

    def completa(self, placa: str) -> dict:
        """Identificação paga: Renavam, chassi e dados do veículo."""
        return self._get(f"/placas-v3/completa/{quote(placa, safe='')}", TIMEOUTS["completa"]) or {}

    def placa(self, placa: str) -> dict:
        return self._get(f"/placa/{quote(placa, safe='')}", TIMEOUTS["placa"]) or {}

    def descobrir_cpf(self, renavam: str) -> dict:
        return self._get(f"/sefaz/descobrir-cpf/{quote(renavam, safe='')}", TIMEOUTS["descobrir_cpf"]) or {}

    def cadastro(self, placa: str) -> dict:
        return self._get(f"/detran/cadastro/{quote(placa, safe='')}", TIMEOUTS["cadastro"]) or {}

    def nada_consta(self, placa: str, chassi: str, renavam: str, doc_type: str, doc_num: str) -> dict:
        params = {"chassi": chassi, "renavam": renavam, "doc_type": doc_type, "doc_num": doc_num}
        return self._get(
            f"/detran/nada-consta-apreendido/{quote(placa, safe='')}", TIMEOUTS["nada_consta"], params
        ) or {}

    def ipva(self, renavam: str) -> dict:
        return self._get(f"/sefaz/{quote(renavam, safe='')}", TIMEOUTS["ipva"]) or {}

    def multas_detran(self, renavam: str, documento: str) -> Any:
        return self._get(
            f"/detran/multas/{quote(renavam, safe='')}", TIMEOUTS["multas"], {"cpf": documento}
        )

    def grm(self, renavam: str, documento: str) -> dict:
        return self._get(
            f"/bradesco/multas/{quote(renavam, safe='')}", TIMEOUTS["grm"], {"cpf": documento}
        ) or {}

    def grt(self, renavam: str, documento: str) -> dict:
        return self._get(
            f"/bradesco/grt/{quote(renavam, safe='')}", TIMEOUTS["grt"], {"cpf": documento}
        ) or {}
