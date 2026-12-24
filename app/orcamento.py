"""Persistência e execução em segundo plano do orçamento veicular.

- Cada consulta vira um registro em `orcamentos`. A tela consulta esse registro a cada 5 segundos.
- A execução roda numa thread. Cada etapa grava o progresso no banco, então a tela acompanha o andamento.
- A identificação paga (Renavam e chassi) fica em `placas_identificacao` e é reaproveitada por placa.
- Só placa nova é cobrada: a que ainda não tem orçamento entregue (Concluído ou Parcial), de qualquer
  usuário. Repetir a placa sai de graça.
- Os créditos são debitados na mesma transação que cria (ou retoma) o orçamento e devolvidos na mesma
  transação que o encerra sem resultado. `custo_creditos` guarda o que está cobrado; vira 0 na devolução.
- Ao reiniciar o sistema, as consultas que estavam em execução são marcadas como erro (a thread se perde).
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any, Optional

from app.credits import debitar_em
from app.database import db_session
from app.orcamento_regras import entregou_resultado, executar
from apibrasil.apiplacas import ApiPlacasService
from apibrasil.base_nacional_v2 import APIBrasilError
from apibrasil.consulta_facil import ConsultaFacilClient

logger = logging.getLogger(__name__)

# Card em `tipos_consulta` que guarda preço, disponibilidade e segmentos do orçamento.
TIPO_ID = "orcamento-veicular"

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


def _placa_nova(conn, placa: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM orcamentos WHERE placa = %s AND status IN ('concluido', 'parcial') LIMIT 1",
        (placa,),
    ).fetchone() is None


def placa_nova(placa: str) -> bool:
    with db_session() as conn:
        return _placa_nova(conn, placa)


def criar(
    user_id: int,
    placa: str,
    renavam: Optional[str],
    chassi: Optional[str],
    documento: Optional[str],
    custo_creditos: int = 0,
    custo_fornecedor_centavos: int = 0,
) -> tuple[int, bool]:
    """Cria o orçamento e debita `custo_creditos` se a placa for nova. Devolve (id, novo).

    Se este usuário já tem um orçamento em execução para a placa, devolve o existente sem cobrar.
    A trava por usuário faz dois envios simultâneos (duplo clique) virarem uma cobrança só.
    Levanta SaldoInsuficienteError sem gravar nada.
    """
    with db_session() as conn:
        conn.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (user_id,))
        existente = conn.execute(
            """
            SELECT id FROM orcamentos
            WHERE user_id = %s AND placa = %s AND status = 'executando'
            ORDER BY id DESC LIMIT 1
            """,
            (user_id, placa),
        ).fetchone()
        if existente:
            return existente["id"], False
        if not _placa_nova(conn, placa):
            custo_creditos = 0
        debitar_em(conn, user_id, custo_creditos)
        row = conn.execute(
            """
            INSERT INTO orcamentos
                (user_id, placa, renavam, chassi, documento, status, custo_creditos, custo_fornecedor_centavos)
            VALUES (%s, %s, %s, %s, %s, 'executando', %s, %s)
            RETURNING id
            """,
            (user_id, placa, renavam, chassi, documento, custo_creditos, custo_fornecedor_centavos),
        ).fetchone()
    return row["id"], True


def _devolver_creditos(conn, orc_id: int) -> int:
    """Devolve o que está cobrado neste orçamento e zera a cobrança. Repetir a chamada não devolve de novo."""
    orc = conn.execute(
        "SELECT user_id, custo_creditos FROM orcamentos WHERE id = %s FOR UPDATE", (orc_id,)
    ).fetchone()
    if not orc or orc["custo_creditos"] <= 0:
        return 0
    conn.execute("UPDATE users SET credits = credits + %s WHERE id = %s", (orc["custo_creditos"], orc["user_id"]))
    conn.execute("UPDATE orcamentos SET custo_creditos = 0 WHERE id = %s", (orc_id,))
    return orc["custo_creditos"]


def _com_aviso_devolucao(mensagem: Optional[str], devolvido: int) -> Optional[str]:
    if devolvido <= 0:
        return mensagem
    aviso = "1 crédito devolvido." if devolvido == 1 else f"{devolvido} créditos devolvidos."
    return f"{mensagem} {aviso}" if mensagem else aviso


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


def reiniciar(
    orc_id: int,
    user_id: int,
    renavam: str,
    chassi: Optional[str],
    documento: Optional[str],
    custo_creditos: int = 0,
    custo_fornecedor_centavos: int = 0,
) -> bool:
    """Retoma uma consulta que parou pedindo o Renavam. Só se for do mesmo usuário e estiver nesse estado.

    Se a placa ainda for nova, cobra de novo, porque a parada devolveu os créditos. Sem saldo, levanta SaldoInsuficienteError e
    o orçamento continua aguardando o Renavam.
    """
    with db_session() as conn:
        orc = conn.execute("SELECT placa FROM orcamentos WHERE id = %s", (orc_id,)).fetchone()
        if not orc:
            return False
        if not _placa_nova(conn, orc["placa"]):
            custo_creditos = 0
        cur = conn.execute(
            """
            UPDATE orcamentos
            SET renavam = %s, chassi = %s, documento = %s, status = 'executando', mensagem = NULL,
                etapas_json = '{}', resultado_json = '{}', finalizado_em = NULL,
                custo_creditos = %s, custo_fornecedor_centavos = %s
            WHERE id = %s AND user_id = %s AND status = 'aguardando_renavam'
            """,
            (renavam, chassi, documento, custo_creditos, custo_fornecedor_centavos, orc_id, user_id),
        )
        if cur.rowcount != 1:
            return False
        debitar_em(conn, user_id, custo_creditos)
        return True


def _progresso(orc_id: int, etapas: dict, dados: dict) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE orcamentos SET etapas_json = %s, resultado_json = %s WHERE id = %s",
            (_json_texto(etapas), _json_texto(dados), orc_id),
        )


def _finalizar(
    orc_id: int, status: str, etapas: dict, dados: dict, mensagem: Optional[str], devolver: bool = False
) -> None:
    with db_session() as conn:
        if devolver:
            mensagem = _com_aviso_devolucao(mensagem, _devolver_creditos(conn, orc_id))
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
        mensagem = _com_aviso_devolucao(mensagem, _devolver_creditos(conn, orc_id))
        conn.execute(
            """
            UPDATE orcamentos SET status = 'erro', mensagem = %s, finalizado_em = timezone('utc', now())
            WHERE id = %s
            """,
            (mensagem, orc_id),
        )


def buscar_renavam_apiplacas(placa: str) -> tuple[Optional[str], Optional[str]]:
    """Renavam pela API Placas (consulta paga só do Renavam). Devolve (renavam, motivo da falha)."""
    try:
        resposta = ApiPlacasService.from_env().consultar_placa("apiplacas-renavam", placa)
    except (APIBrasilError, RuntimeError) as exc:
        logger.warning("Renavam não obtido na API Placas: %s", exc)
        return None, getattr(exc, "message", str(exc))
    bloco = resposta["data"]["renavam"]
    if isinstance(bloco, dict):
        dados = bloco.get("dados") if isinstance(bloco.get("dados"), dict) else bloco
        bloco = dados.get("renavam")
    if not bloco:
        return None, "a resposta não trouxe o Renavam"
    return str(bloco), None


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
            buscar_renavam=buscar_renavam_apiplacas,
        )
        if out["aguardando_renavam"]:
            _finalizar(orc_id, "aguardando_renavam", out["etapas"], out["dados"],
                       "Não encontramos o Renavam deste veículo. Informe-o para continuar.", devolver=True)
        else:
            situacao = out["dados"]["resumo"]["situacao"]
            if entregou_resultado(out["etapas"]):
                _finalizar(orc_id, situacao, out["etapas"], out["dados"], None)
            else:
                # Vira erro para não contar como orçamento entregue: a placa continua nova.
                out["dados"]["resumo"]["situacao"] = "erro"
                _finalizar(orc_id, "erro", out["etapas"], out["dados"],
                           "Nenhuma fonte de débitos respondeu. Tente novamente mais tarde.", devolver=True)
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
    """Na inicialização: consultas que estavam em execução perderam a thread, então viram erro e devolvem os créditos."""
    with db_session() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM orcamentos WHERE status = 'executando'").fetchall()]
    for orc_id in ids:
        _finalizar_erro(orc_id, "Interrompida por reinício do sistema. Inicie a consulta novamente.")
