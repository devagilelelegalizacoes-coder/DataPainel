"""Emissões automáticas pela União 21 (CRLV-e, códigos de segurança e ATPV-e).

O documento não sai na hora: a consulta fica em "processando" e é atualizada quando alguém abre a
página dela ou a lista de consultas. Não há thread em segundo plano, então um reinício do servidor
não perde pedido.

Cobrança: o crédito é debitado antes do pedido e só é devolvido quando há certeza de que não haverá
documento (recusa da União 21, status de erro, ou pedido que não apareceu depois de PRAZO_SEM_PEDIDO).
Tempo esgotado no envio NÃO devolve na hora, porque o fornecedor pode ter recebido e cobrado.

A resposta de POST /uniao21/emitir não está documentada. Por isso o pedido é identificado na lista de
solicitações: o item novo (não existia antes do envio) com o mesmo serviço e a mesma placa.
"""

from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass

from app.credits import debitar_em
from app.database import db_session
from apibrasil.base_nacional_v2 import APIBrasilError
from apibrasil.uniao21 import Uniao21Service

logger = logging.getLogger(__name__)

PRAZO_SEM_PEDIDO = 30 * 60  # segundos
STATUS = "processando"


@dataclass(frozen=True)
class Servico:
    codigo: str  # nome do serviço na União 21
    titulo: str  # como o serviço aparece na lista de solicitações
    nome: str
    descricao: str
    custo_centavos: int
    preco_creditos: int  # preço inicial do card; o admin pode mudar
    parametro: str = "placa"  # placa | chassi
    pede_renavam: bool = False


SERVICOS = {
    "uniao21-crlv": Servico("crlv_e", "CRLV-e · Emissão", "CRLV-e (emissão)", "CRLV-e do veículo em PDF.", 1000, 20),
    "uniao21-reemissao": Servico("reemissao", "CRLV-e · Reemissão", "CRLV-e (reemissão)", "Reemissão do CRLV-e em PDF.", 7000, 140),
    "uniao21-crv": Servico("crv_e", "Código de Segurança", "Código de Segurança (CRV-e)", "Código de segurança do CRV-e em PDF.", 500, 10),
    "uniao21-atpv": Servico("atpv_e", "Código de Segurança 2", "Código de Segurança 2 (ATPV-e)", "Exige placa e Renavam.", 500, 10, pede_renavam=True),
    "uniao21-atpv-2via": Servico("atpv_e_consulta_placa", "2ª Via do ATPV-e", "2ª via do ATPV-e", "2ª via do ATPV-e em PDF, pela placa.", 1500, 30),
    "uniao21-atpv-primeira": Servico("atpv_e_primeira_licenca", "2º ATPV-e · Primeira licença", "2ª via do ATPV-e (primeira licença)", "2ª via do ATPV-e de veículo sem placa, pelo chassi.", 1500, 30, parametro="chassi"),
}


def _servico_api() -> Uniao21Service:
    return Uniao21Service.from_env()


def _itens(resposta: dict) -> list[dict]:
    itens = resposta.get("itens")
    if itens is None and isinstance(resposta.get("data"), dict):
        itens = resposta["data"].get("itens")
    if not isinstance(itens, list):
        raise APIBrasilError("A União 21 devolveu a lista de pedidos em formato inesperado")
    return [i for i in itens if isinstance(i, dict) and i.get("id") is not None]


def solicitar(user_id: int, tipo_id: str, valor: str, renavam: str | None, custo_creditos: int) -> int:
    """Debita, envia o pedido e devolve o id da consulta.

    Levanta APIBrasilError/RuntimeError antes de cobrar se a União 21 não responder, e
    SaldoInsuficienteError se o cliente não tiver créditos. Um pedido igual ainda em andamento é
    devolvido sem nova cobrança (clique duplo).
    """
    servico = SERVICOS[tipo_id]
    api = _servico_api()
    antes = [str(i["id"]) for i in _itens(api.solicitacoes())]

    with db_session() as conn:
        conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,))
        aberta = conn.execute(
            "SELECT id FROM consultas WHERE user_id = %s AND tipo = %s AND placa = %s AND status = %s",
            (user_id, tipo_id, valor, STATUS),
        ).fetchone()
        if aberta:
            return aberta["id"]
        debitar_em(conn, user_id, custo_creditos)
        consulta_id = conn.execute(
            """
            INSERT INTO consultas (user_id, tipo, placa, custo_creditos, status, resultado_resumo,
                                   resultado_json, custo_apibrasil_centavos)
            VALUES (%s, %s, %s, %s, %s, 'Aguardando a União 21', %s, %s)
            RETURNING id
            """,
            (user_id, tipo_id, valor, custo_creditos, STATUS, json.dumps({"antes": antes}), servico.custo_centavos),
        ).fetchone()["id"]

    corpo = {"placas": [valor] if servico.parametro == "placa" else [],
             "renavam": renavam, "chassi": valor if servico.parametro == "chassi" else None}
    try:
        api.emitir(servico.codigo, corpo)
    except APIBrasilError as exc:
        if 400 <= exc.status_code < 500 and exc.status_code != 408:
            _falhar(consulta_id, f"A União 21 recusou o pedido: {exc.message}")
            return consulta_id
        logger.warning("Envio do pedido %s sem confirmação: %s", consulta_id, exc)
    except Exception:
        logger.exception("Envio do pedido %s sem confirmação", consulta_id)
    atualizar(consulta_id, api)
    return consulta_id


def atualizar(consulta_id: int, api: Uniao21Service | None = None) -> None:
    """Avança um pedido em andamento. Falhas de consulta não mudam nada: tenta de novo depois."""
    try:
        _atualizar(consulta_id, api)
    except Exception:
        logger.warning("Não foi possível atualizar o pedido %s na União 21", consulta_id, exc_info=True)


def atualizar_pendentes(user_id: int, limite: int = 5) -> None:
    with db_session() as conn:
        linhas = conn.execute(
            "SELECT id FROM consultas WHERE user_id = %s AND status = %s ORDER BY id LIMIT %s",
            (user_id, STATUS, limite),
        ).fetchall()
    for linha in linhas:
        atualizar(linha["id"])


def _atualizar(consulta_id: int, api: Uniao21Service | None) -> None:
    with db_session() as conn:
        consulta = conn.execute(
            """
            SELECT tipo, placa, fornecedor_id, resultado_json,
                   EXTRACT(EPOCH FROM timezone('utc', now()) - created_at) AS idade
            FROM consultas WHERE id = %s AND status = %s
            """,
            (consulta_id, STATUS),
        ).fetchone()
    if not consulta:
        return
    api = api or _servico_api()
    pedido = consulta["fornecedor_id"] or _localizar(consulta_id, consulta, api)
    if not pedido:
        if consulta["idade"] > PRAZO_SEM_PEDIDO:
            _falhar(consulta_id, "O pedido não chegou à União 21.")
        return

    documento = api.documento(pedido)
    status = str(documento.get("status", "")).lower()
    if status == "erro":
        _falhar(consulta_id, str(documento.get("erro") or "A União 21 não conseguiu emitir o documento."))
    elif documento.get("pdf_pronto"):
        pdf = api.documento_pdf(pedido)
        if not pdf.startswith(b"%PDF"):
            raise APIBrasilError("A União 21 não devolveu um PDF")
        _concluir(consulta_id, consulta["placa"], documento, pdf)


def _localizar(consulta_id: int, consulta: dict, api: Uniao21Service) -> str | None:
    servico = SERVICOS[consulta["tipo"]]
    antes = set(json.loads(consulta["resultado_json"] or "{}").get("antes", []))
    novos = [
        str(i["id"]) for i in _itens(api.solicitacoes())
        if str(i["id"]) not in antes
        and i.get("titulo") == servico.titulo
        # Sem placa ainda (primeira licença): só o serviço identifica.
        and (servico.parametro == "chassi" or str(i.get("placa", "")).upper() == consulta["placa"])
    ]
    for pedido in sorted(novos, key=int):
        with db_session() as conn:
            # Um pedido do fornecedor pertence a uma consulta só.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (pedido,))
            if conn.execute("SELECT 1 FROM consultas WHERE fornecedor_id = %s", (pedido,)).fetchone():
                continue
            conn.execute("UPDATE consultas SET fornecedor_id = %s WHERE id = %s", (pedido, consulta_id))
        return pedido
    return None


def _falhar(consulta_id: int, mensagem: str) -> None:
    """Encerra com erro e devolve o crédito na mesma transação, uma única vez."""
    with db_session() as conn:
        consulta = conn.execute(
            "SELECT user_id, custo_creditos FROM consultas WHERE id = %s AND status = %s FOR UPDATE",
            (consulta_id, STATUS),
        ).fetchone()
        if not consulta:
            return
        conn.execute(
            "UPDATE users SET credits = credits + %s WHERE id = %s",
            (consulta["custo_creditos"], consulta["user_id"]),
        )
        aviso = " Créditos devolvidos." if consulta["custo_creditos"] else ""
        conn.execute(
            """
            UPDATE consultas SET status = 'erro', custo_creditos = 0, erro_mensagem = %s,
                resultado_json = NULL, resultado_resumo = NULL, concluido_em = timezone('utc', now())
            WHERE id = %s
            """,
            (mensagem + aviso, consulta_id),
        )


def _concluir(consulta_id: int, placa: str, documento: dict, pdf: bytes) -> None:
    detalhes = documento.get("detalhes") if isinstance(documento.get("detalhes"), dict) else {}
    detalhes = {k: v for k, v in detalhes.items() if k != "Valor debitado"}  # é o nosso custo
    with db_session() as conn:
        conn.execute(
            """
            UPDATE consultas SET status = 'sucesso', resultado_resumo = 'Documento emitido',
                resultado_json = %s, anexo_blob = %s, anexo_nome = %s, anexo_tipo = 'application/pdf',
                anexo_tamanho_original = %s, concluido_em = timezone('utc', now())
            WHERE id = %s AND status = %s
            """,
            (json.dumps({"data": detalhes}, ensure_ascii=False), gzip.compress(pdf), f"{placa}.pdf",
             len(pdf), consulta_id, STATUS),
        )
