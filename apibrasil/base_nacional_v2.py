from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional, TypedDict

import requests


# Campos da conta da APIBrasil que nunca devem sair do backend (nem para tela, PDF ou banco).
CAMPOS_CONTA = ("balance", "email", "user", "usuario", "token", "saldo", "password", "senha")


def remover_campos_conta(body):
    """Remove do topo da resposta os campos da conta. O saldo já foi lido antes, na sessão."""
    if isinstance(body, dict):
        return {k: v for k, v in body.items() if k not in CAMPOS_CONTA}
    return body


class BaseNacionalV2Payload(TypedDict):
    tipo: str
    placa: str
    homolog: bool


class BaseNacionalV2Response(TypedDict, total=False):
    status: bool
    message: str
    dados: dict


class APIBrasilError(Exception):
    def __init__(self, message: str, status_code: int, error_code: Optional[str] = None) -> None:
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(f"[{status_code}] {message}")


class APIBrasilTimeoutError(APIBrasilError):
    pass


# Campos de controle da resposta: sozinhos, não são resultado de consulta.
CAMPOS_CONTROLE = ("error", "error_code", "message", "status", "status_code", "code", "success")


def verificar_erro_negocio(body, status_code: int) -> None:
    """Levanta APIBrasilError quando uma resposta HTTP 2xx não traz o resultado da consulta.

    A APIBrasil responde HTTP 200 mesmo quando há erro de negócio: o indicador é o campo "error".
    Sem esta checagem a consulta é dada como sucesso e o cliente paga por ela.
    """
    if not isinstance(body, dict):
        raise APIBrasilError("Resposta inválida da APIBrasil", status_code=status_code)

    if body.get("error") is True:
        raise APIBrasilError(
            body.get("message") or "Consulta não concluída pela APIBrasil",
            status_code=status_code,
            error_code=body.get("error_code"),
        )

    if not any(chave not in CAMPOS_CONTROLE and chave not in CAMPOS_CONTA for chave in body):
        raise APIBrasilError(
            body.get("message") or "Resposta da APIBrasil sem dados da consulta",
            status_code=status_code,
        )


@dataclass(frozen=True)
class APIBrasilConfig:
    bearer_token: str
    base_url: str = "https://gateway.apibrasil.io/api/v2"
    timeout: int = 30

    @classmethod
    def from_env(cls) -> "APIBrasilConfig":
        token = os.getenv("APIBRASIL_BEARER_TOKEN")
        if not token:
            raise RuntimeError("APIBRASIL_BEARER_TOKEN não configurado no ambiente (.env)")
        base_url = os.getenv("APIBRASIL_BASE_URL", cls.base_url)
        timeout = int(os.getenv("APIBRASIL_TIMEOUT", cls.timeout))
        return cls(bearer_token=token, base_url=base_url, timeout=timeout)


class BaseNacionalV2Service:
    ENDPOINT = "/consulta/veiculos/credits"

    def __init__(
        self,
        config: APIBrasilConfig,
        http_client: Optional[requests.Session] = None,
    ) -> None:
        self._config = config
        self._http = http_client or sessao_apibrasil()

    def consultar_placa(self, placa: str, homolog: bool = False) -> BaseNacionalV2Response:
        payload: BaseNacionalV2Payload = {
            "tipo": "base-nacional-v2",
            "placa": placa,
            "homolog": homolog,
        }
        url = f"{self._config.base_url}{self.ENDPOINT}"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._config.bearer_token}",
        }

        try:
            response = self._http.post(
                url,
                json=payload,
                headers=headers,
                timeout=self._config.timeout,
            )
        except requests.Timeout as exc:
            raise APIBrasilTimeoutError(
                "Timeout ao consultar Base Nacional V2", status_code=408
            ) from exc
        except requests.RequestException as exc:
            raise APIBrasilError(
                f"Falha de conexão com APIBrasil: {exc}", status_code=0
            ) from exc

        return self._handle_response(response)

    @staticmethod
    def _handle_response(response: requests.Response) -> BaseNacionalV2Response:
        try:
            body = response.json()
        except ValueError:
            body = {}

        if not response.ok:
            message = body.get("message") or response.reason or "Erro desconhecido"
            error_code = body.get("error") or body.get("error_code")
            raise APIBrasilError(message, status_code=response.status_code, error_code=error_code)

        verificar_erro_negocio(body, response.status_code)

        return remover_campos_conta(body)


class SessaoAPIBrasil(requests.Session):
    """Sessão HTTP que acompanha o saldo de créditos da APIBrasil.

    Cada resposta traz `balance`; guardamos esse valor para bloquear consultas antes de cobrar
    o cliente quando o saldo não cobre o custo. Um 402 (saldo insuficiente) zera o saldo conhecido.
    Falhas ao gravar o saldo nunca interrompem a consulta.
    """

    def post(self, url, *args, **kwargs):
        response = super().post(url, *args, **kwargs)
        try:
            from app.saldo_apibrasil import parse_valor_brl, registrar_saldo_observado

            if response.status_code == 402:
                registrar_saldo_observado(0)
            else:
                body = response.json()
                if isinstance(body, dict) and "balance" in body:
                    centavos = parse_valor_brl(body["balance"])
                    if centavos is not None:
                        registrar_saldo_observado(centavos)
        except Exception:  # noqa: BLE001 - monitoramento nunca deve quebrar a consulta
            pass
        return response


def sessao_apibrasil() -> requests.Session:
    return SessaoAPIBrasil()
