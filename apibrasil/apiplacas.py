"""Integração com a API Placas (https://apiplacas.com.br, base https://wdapi2.com.br/v3).

Autenticação: cabeçalho `Authorization: Bearer <token>` em todas as rotas.
Rotas usadas pelo sistema:
  /completa/{placa}      basico + motor + chassi + renavam (uma cobrança vehicle_full)
  /basico-fipe/{placa}   basico + fipe
  /fipe/{placa}          fipe
  /saldo                 saldo da conta (sem cobrança)

Os erros de negócio vêm em HTTP 4xx com `code` e `message`. Quando um bloco vem com
`error: true`, a consulta é tratada como falha.
"""

from __future__ import annotations

import os
from typing import Optional

import requests

from apibrasil.base_nacional_v2 import APIBrasilError, APIBrasilTimeoutError, sessao_apibrasil

BASE_URL_PADRAO = "https://wdapi2.com.br/v3"
TIMEOUT_PADRAO = 30

# Campos de controle da resposta, que não são blocos de dados.
CAMPOS_CONTROLE = {"execucao_total", "error", "message", "status_code"}

# Rota de cada consulta do sistema (tipo_id -> caminho da API)
ROTAS = {
    "apiplacas-completa": "/completa/{placa}",
    "apiplacas-basico-fipe": "/basico-fipe/{placa}",
    "apiplacas-fipe": "/fipe/{placa}",
    "apiplacas-basico": "/basico/{placa}",
    "apiplacas-chassi": "/chassi/{placa}",
    "apiplacas-renavam": "/renavam/{placa}",
    "apiplacas-motor": "/motor/{placa}",
    "apiplacas-motor-chassi": "/motor-chassi/{placa}",
}


class ApiPlacasService:
    def __init__(
        self,
        token: str,
        base_url: str = BASE_URL_PADRAO,
        timeout: int = TIMEOUT_PADRAO,
        http_client: Optional[requests.Session] = None,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._http = http_client or sessao_apibrasil()

    @classmethod
    def from_env(cls) -> "ApiPlacasService":
        token = os.getenv("APIPLACAS_TOKEN")
        if not token:
            raise RuntimeError("APIPLACAS_TOKEN não configurado no ambiente (.env)")
        return cls(
            token=token,
            base_url=os.getenv("APIPLACAS_BASE_URL", BASE_URL_PADRAO),
            timeout=int(os.getenv("APIPLACAS_TIMEOUT", TIMEOUT_PADRAO)),
        )

    def _get(self, caminho: str) -> dict:
        url = f"{self._base_url}{caminho}"
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        try:
            response = self._http.get(url, headers=headers, timeout=self._timeout)
        except requests.Timeout as exc:
            raise APIBrasilTimeoutError("Tempo esgotado ao consultar a API Placas", status_code=408) from exc
        except requests.RequestException as exc:
            raise APIBrasilError(f"Falha de conexão com a API Placas: {exc}", status_code=0) from exc
        return self._tratar_resposta(response)

    @staticmethod
    def _tratar_resposta(response: requests.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            body = {}

        if not response.ok:
            code = body.get("code") if isinstance(body, dict) else None
            message = body.get("message") if isinstance(body, dict) else None
            if code == "saldo_insuficiente" or response.status_code == 402:
                raise APIBrasilError("Saldo insuficiente na API Placas", status_code=402, error_code=code)
            if code == "placa_nao_encontrada" or response.status_code == 404:
                raise APIBrasilError(
                    message or "Nenhum registro encontrado para a placa informada",
                    status_code=404,
                    error_code="placa_nao_encontrada",
                )
            if code == "placa_invalida":
                raise APIBrasilError(message or "Placa inválida", status_code=400, error_code=code)
            if response.status_code == 401:
                # Problema de configuração do sistema (token), não do cliente.
                raise APIBrasilError("Serviço indisponível: credencial da API Placas inválida", status_code=401, error_code=code)
            raise APIBrasilError(message or "Erro na API Placas", status_code=response.status_code, error_code=code)

        if not isinstance(body, dict) or body.get("error") is True:
            mensagem = body.get("message") if isinstance(body, dict) else None
            raise APIBrasilError(mensagem or "Consulta não concluída pela API Placas", status_code=response.status_code)

        blocos = {k: v for k, v in body.items() if k not in CAMPOS_CONTROLE}
        for nome, bloco in blocos.items():
            if isinstance(bloco, dict) and bloco.get("error") is True:
                raise APIBrasilError(
                    bloco.get("message") or f"Bloco {nome} não concluído pela API Placas",
                    status_code=response.status_code,
                )
        if not blocos:
            raise APIBrasilError("Resposta da API Placas sem dados do veículo", status_code=response.status_code)

        # Só os blocos de dados seguem para o sistema (sem campos de controle).
        return {"data": blocos}

    def consultar_placa(self, tipo_id: str, placa: str) -> dict:
        caminho = ROTAS[tipo_id].format(placa=placa)
        return self._get(caminho)

    def saldo_centavos(self) -> int | None:
        """Saldo da conta na API Placas, em centavos, ou None se a resposta não trouxer o campo."""
        body = self._get_bruto("/saldo")
        for chave in ("saldo_centavos", "balance_cents", "saldo"):
            valor = body.get(chave) if isinstance(body, dict) else None
            if isinstance(valor, dict):
                valor = valor.get("saldo_centavos") or valor.get("balance_cents")
            if isinstance(valor, (int, float)):
                return int(valor)
        return None

    def _get_bruto(self, caminho: str) -> dict:
        url = f"{self._base_url}{caminho}"
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        try:
            response = self._http.get(url, headers=headers, timeout=self._timeout)
            body = response.json()
        except (requests.RequestException, ValueError):
            return {}
        return body if isinstance(body, dict) else {}


def saldo_insuficiente_apiplacas(custo_centavos: int) -> bool:
    """True quando o saldo da API Placas (consultado agora) não cobre o custo da consulta.

    Se não for possível ler o saldo, não bloqueia: a própria consulta trata a falha e estorna o crédito.
    """
    try:
        saldo = ApiPlacasService.from_env().saldo_centavos()
    except (RuntimeError, APIBrasilError, requests.RequestException):
        return False
    return saldo is not None and saldo < custo_centavos
