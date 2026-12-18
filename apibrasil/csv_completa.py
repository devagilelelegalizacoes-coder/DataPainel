from __future__ import annotations

from typing import Optional, TypedDict

import requests

from apibrasil.base_nacional_v2 import (
    APIBrasilConfig,
    APIBrasilError,
    APIBrasilTimeoutError,
    sessao_apibrasil,
)


class CsvCompletaPayload(TypedDict):
    tipo: str
    placa: str
    homolog: bool


class CsvCompletaResponse(TypedDict, total=False):
    data: dict


TIPO_APIBRASIL = "csv-renainf-renajud-bin-proprietario"


class CsvCompletaService:
    """CSV Completa (APIBrasil): dados do veículo, proprietário atual, comunicação de venda,
    multas Renainf, bloqueios Renajud, recall, laudo CSV e PDF. Consulta síncrona por placa, R$ 4,00.
    """

    ENDPOINT = "/consulta/veiculos/credits"

    def __init__(
        self,
        config: APIBrasilConfig,
        http_client: Optional[requests.Session] = None,
    ) -> None:
        self._config = config
        self._http = http_client or sessao_apibrasil()

    def consultar_placa(self, placa: str, homolog: bool = False) -> CsvCompletaResponse:
        payload: CsvCompletaPayload = {
            "tipo": TIPO_APIBRASIL,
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
                "Timeout ao consultar CSV Completa", status_code=408
            ) from exc
        except requests.RequestException as exc:
            raise APIBrasilError(
                f"Falha de conexão com APIBrasil: {exc}", status_code=0
            ) from exc

        return self._handle_response(response)

    @staticmethod
    def _handle_response(response: requests.Response) -> CsvCompletaResponse:
        try:
            body = response.json()
        except ValueError:
            body = {}

        if response.status_code == 402:
            raise APIBrasilError("Saldo insuficiente na APIBrasil", status_code=402)

        if not response.ok:
            message = body.get("message") or response.reason or "Erro desconhecido"
            error_code = body.get("error_code")
            raise APIBrasilError(message, status_code=response.status_code, error_code=error_code)

        # A APIBrasil responde HTTP 200 mesmo quando há erro de negócio: o indicador é o campo "error".
        if body.get("error") is True:
            raise APIBrasilError(
                body.get("message") or "Consulta não concluída pela APIBrasil",
                status_code=response.status_code,
            )

        dados = body.get("data")
        if not isinstance(dados, dict):
            raise APIBrasilError("Resposta da APIBrasil sem dados do veículo", status_code=response.status_code)

        # Só o bloco "data" é repassado. Os campos do topo (usuário, e-mail, saldo) não devem
        # chegar ao cliente nem ao banco.
        return {"data": dados}
