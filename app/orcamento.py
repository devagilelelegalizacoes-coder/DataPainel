"""Persistência e execução em segundo plano do orçamento veicular.

- Cada consulta vira um registro em `orcamentos`. A tela consulta esse registro a cada 5 segundos.
- A execução roda numa thread. Cada etapa grava o progresso no banco, então a tela acompanha o andamento.
- A identificação paga (Renavam e chassi) fica em `placas_identificacao` e é reaproveitada por placa.
- Ao reiniciar o sistema, as consultas que estavam em execução são marcadas como erro (a thread se perde).
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Optional

from app.database import db_session
from app.orcamento_regras import executar
from apibrasil.consulta_facil import ConsultaFacilClient

logger = logging.getLogger(__name__)

STATUS_ROTULO = {
    "executando": "Em execução",
    "concluido": "Concluído",
    "parcial": "Parcial",
    "aguardando_renavam": "Aguardando Renavam",
    "erro": "Erro",
}
STATUS_BADGE = {
    "executando": "badge-em_atendimento",
    "concluido": "badge-sucesso",
    "parcial": "badge-pendente",
    "aguardando_renavam": "badge-pendente",
    "erro": "badge-erro",
}


class CacheIdentificacao:
    """Cache da identificação paga (Renavam e chassi) por placa."""

    def get(self, placa: str) -> Optional[dict]:
        with db_session() as conn:
            row = conn.execute(
                "SELECT renavam, chassi, dados_json FROM placas_identificacao WHERE placa = %s",
                (placa,),
            ).fetchone()
        if not row:
            return None
        return {
            "renavam": row["renavam"],
            "chassi": row["chassi"],
            "dados": json.loads(row["dados_json"] or "{}"),
        }

    def set(self, placa: str, renavam: str, chassi: Optional[str], dados: dict) -> None:
        with db_session() as conn:
            conn.execute(
                """
                INSERT INTO placas_identificacao (placa, renavam, chassi, dados_json)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (placa) DO UPDATE
                SET renavam = EXCLUDED.renavam, chassi = EXCLUDED.chassi,
                    dados_json = EXCLUDED.dados_json, atualizado_em = timezone('utc', now())
                """,
                (placa, renavam, chassi, json.dumps(dados, ensure_ascii=False, default=str)),
            )


def _json_texto(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False, default=str)


def criar(user_id: int, placa: str, renavam: Optional[str], chassi: Optional[str], documento: Optional[str]) -> int:
    with db_session() as conn:
        row = conn.execute(
            """
            INSERT INTO orcamentos (user_id, placa, renavam, chassi, documento, status)
            VALUES (%s, %s, %s, %s, %s, 'executando')
            RETURNING id
            """,
            (user_id, placa, renavam, chassi, documento),
        ).fetchone()
    return row["id"]


def em_execucao_para(placa: str) -> Optional[int]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT id FROM orcamentos WHERE placa = %s AND status = 'executando' ORDER BY id DESC LIMIT 1",
            (placa,),
        ).fetchone()
    return row["id"] if row else None


def buscar(orc_id: int) -> Optional[dict]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT o.*, u.name AS usuario_nome
            FROM orcamentos o
            JOIN users u ON u.id = o.user_id
            WHERE o.id = %s
            """,
            (orc_id,),
        ).fetchone()
    if not row:
        return None
    return {
        **row,
        "etapas": json.loads(row["etapas_json"] or "{}"),
        "resultado": json.loads(row["resultado_json"] or "{}"),
    }


def listar(user_id: Optional[int], limit: int = 30) -> list[dict]:
    """Histórico. Com user_id=None, lista de todos os usuários (uso do administrador)."""
    sql = """
        SELECT o.id, o.placa, o.status, o.criado_em, o.resultado_json, u.name AS usuario_nome
        FROM orcamentos o
        JOIN users u ON u.id = o.user_id
    """
    params: list = []
    if user_id is not None:
        sql += " WHERE o.user_id = %s"
        params.append(user_id)
    sql += " ORDER BY o.id DESC LIMIT %s"
    params.append(limit)
    with db_session() as conn:
        rows = conn.execute(sql, params).fetchall()
    saida = []
    for row in rows:
        resultado = json.loads(row["resultado_json"] or "{}")
        resumo = resultado.get("resumo") or {}
        saida.append({
            "id": row["id"],
            "placa": row["placa"],
            "status": row["status"],
            "criado_em": row["criado_em"],
            "usuario_nome": row["usuario_nome"],
            "total_centavos": resumo.get("total_obrigatorio_centavos"),
        })
    return saida


def reiniciar(orc_id: int, user_id: int, renavam: str, chassi: Optional[str], documento: Optional[str]) -> bool:
    """Retoma uma consulta que parou pedindo o Renavam. Só se for do mesmo usuário e estiver nesse estado."""
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE orcamentos
            SET renavam = %s, chassi = %s, documento = %s, status = 'executando', mensagem = NULL,
                etapas_json = '{}', resultado_json = '{}', finalizado_em = NULL
            WHERE id = %s AND user_id = %s AND status = 'aguardando_renavam'
            """,
            (renavam, chassi, documento, orc_id, user_id),
        )
        return cur.rowcount == 1


def _progresso(orc_id: int, etapas: dict, dados: dict) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE orcamentos SET etapas_json = %s, resultado_json = %s WHERE id = %s",
            (_json_texto(etapas), _json_texto(dados), orc_id),
        )


def _finalizar(orc_id: int, status: str, etapas: dict, dados: dict, mensagem: Optional[str]) -> None:
    with db_session() as conn:
        conn.execute(
            """
            UPDATE orcamentos
            SET status = %s, etapas_json = %s, resultado_json = %s, mensagem = %s,
                finalizado_em = timezone('utc', now())
            WHERE id = %s
            """,
            (status, _json_texto(etapas), _json_texto(dados), mensagem, orc_id),
        )


def _finalizar_erro(orc_id: int, mensagem: str) -> None:
    with db_session() as conn:
        conn.execute(
            """
            UPDATE orcamentos SET status = 'erro', mensagem = %s, finalizado_em = timezone('utc', now())
            WHERE id = %s
            """,
            (mensagem, orc_id),
        )


def _rodar(orc_id: int) -> None:
    orc = buscar(orc_id)
    if not orc:
        return
    try:
        api = ConsultaFacilClient.from_env()
        out = executar(
            orc["placa"],
            orc["renavam"],
            orc["chassi"],
            orc["documento"],
            api,
            CacheIdentificacao(),
            lambda etapas, dados: _progresso(orc_id, etapas, dados),
        )
        if out["aguardando_renavam"]:
            _finalizar(orc_id, "aguardando_renavam", out["etapas"], out["dados"],
                       "Não encontramos o Renavam deste veículo. Informe-o para continuar.")
        else:
            situacao = out["dados"]["resumo"]["situacao"]
            _finalizar(orc_id, situacao, out["etapas"], out["dados"], None)
    except RuntimeError as exc:
        # Configuração ausente (variáveis de ambiente). A mensagem não contém segredos.
        logger.error("Orçamento %s não executado: %s", orc_id, exc)
        _finalizar_erro(orc_id, str(exc))
    except Exception as exc:  # noqa: BLE001 - a thread não pode morrer sem registrar o erro
        logger.error("Orçamento %s falhou inesperadamente (%s)", orc_id, type(exc).__name__)
        _finalizar_erro(orc_id, "Erro inesperado ao executar a consulta. Tente novamente.")


def iniciar(orc_id: int) -> None:
    threading.Thread(target=_rodar, args=(orc_id,), daemon=True, name=f"orcamento-{orc_id}").start()


def marcar_interrompidos() -> None:
    """Na inicialização: consultas que estavam em execução perderam a thread, então viram erro."""
    with db_session() as conn:
        conn.execute(
            """
            UPDATE orcamentos
            SET status = 'erro', mensagem = 'Interrompida por reinício do sistema. Inicie a consulta novamente.',
                finalizado_em = timezone('utc', now())
            WHERE status = 'executando'
            """
        )
