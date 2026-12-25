"""Consulta a um fornecedor cadastrado pelo painel (Admin > Fornecedores).

Serve para APIs que respondem na hora, em JSON, com um valor (placa, chassi...) por consulta.
O cliente só é cobrado quando a resposta traz dados sem nenhum indicador de erro.

As mensagens de erro são fixas ou vêm do corpo da resposta, nunca da exceção do `requests`:
ela inclui a URL, que pode carregar a chave de acesso.
"""

from __future__ import annotations

import json
from urllib.parse import quote

import requests

from apibrasil.base_nacional_v2 import (
    APIBrasilError,
    APIBrasilTimeoutError,
    remover_campos_conta,
    verificar_erro_negocio,
)

MARCADORES = ("{placa}", "{valor}")


def substituir(modelo, valor: str):
    """Troca {placa}/{valor} nos textos de um JSON já interpretado, sem montar JSON por concatenação."""
    if isinstance(modelo, str):
        for marcador in MARCADORES:
            modelo = modelo.replace(marcador, valor)
        return modelo
    if isinstance(modelo, dict):
        return {chave: substituir(item, valor) for chave, item in modelo.items()}
    if isinstance(modelo, list):
        return [substituir(item, valor) for item in modelo]
    return modelo


def montar_corpo(codigo: str, corpo: str, valor: str) -> dict:
    """Corpo do POST. Sem um corpo próprio, usa o formato da APIBrasil."""
    if corpo.strip():
        return substituir(json.loads(corpo), valor)
    return {"tipo": codigo, "placa": valor, "homolog": False}


def _tem_bloco_com_erro(dados) -> bool:
    if isinstance(dados, dict):
        if dados.get("error") not in (None, False, "", 0):
            return True
        return any(_tem_bloco_com_erro(item) for item in dados.values())
    if isinstance(dados, list):
        return any(_tem_bloco_com_erro(item) for item in dados)
    return False


def _sem_chave(dados, chave: str):
    """Remove a chave de acesso caso o fornecedor a devolva na resposta."""
    if isinstance(dados, str):
        return dados.replace(chave, "***")
    if isinstance(dados, dict):
        return {k: _sem_chave(v, chave) for k, v in dados.items()}
    if isinstance(dados, list):
        return [_sem_chave(item, chave) for item in dados]
    return dados


def interpretar(response: requests.Response, chave: str) -> dict:
    try:
        body = response.json()
    except ValueError:
        body = None
    body = _sem_chave(body, chave)
    mensagem = body.get("message") if isinstance(body, dict) else None
    mensagem = mensagem if isinstance(mensagem, str) else None
    status = response.status_code

    if not 200 <= status < 300:
        raise APIBrasilError(mensagem or f"O fornecedor respondeu com erro {status}", status_code=status)
    if isinstance(body, list) and body:
        body = {"data": body}
    if not isinstance(body, dict):
        raise APIBrasilError("Resposta do fornecedor não é um JSON válido", status_code=status)

    verificar_erro_negocio(body, status)
    if (
        body.get("status") is False
        or body.get("success") is False
        or body.get("agrupados_errors")
        or ("data" in body and not body["data"])
        or _tem_bloco_com_erro(body)
    ):
        raise APIBrasilError(mensagem or "Consulta não concluída pelo fornecedor", status_code=status)
    return remover_campos_conta(body)


class ConsultaGenericaService:
    def __init__(
        self,
        base_url: str,
        auth_tipo: str,
        auth_nome: str,
        chave: str,
        timeout: int,
        http_client: requests.Session | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._auth_tipo = auth_tipo
        self._auth_nome = auth_nome
        self._chave = chave
        self._timeout = timeout
        self._http = http_client or requests.Session()

    def consultar(self, metodo: str, caminho: str, codigo: str, corpo: str, valor: str) -> dict:
        url = self._base_url + substituir(caminho, quote(valor, safe=""))
        headers = {"Accept": "application/json"}
        params = {}
        if self._auth_tipo == "bearer":
            headers["Authorization"] = f"Bearer {self._chave}"
        elif self._auth_tipo == "header":
            headers[self._auth_nome] = self._chave
        else:
            params[self._auth_nome] = self._chave

        # Sem seguir redirecionamento: a chave não pode ir parar em outro endereço.
        opcoes = {"headers": headers, "params": params, "timeout": self._timeout, "allow_redirects": False}
        try:
            if metodo == "GET":
                response = self._http.get(url, **opcoes)
            else:
                response = self._http.post(url, json=montar_corpo(codigo, corpo, valor), **opcoes)
        except requests.Timeout:
            raise APIBrasilTimeoutError("O fornecedor demorou demais para responder", status_code=408) from None
        except requests.RequestException:
            raise APIBrasilError("Falha de conexão com o fornecedor", status_code=0) from None
        return interpretar(response, self._chave)
