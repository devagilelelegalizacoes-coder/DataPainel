"""Chaves de acesso à API, geradas pelo administrador para os despachantes credenciados.

A chave aparece uma única vez, na criação. No banco fica só o hash SHA-256: como ela é um valor
aleatório longo, não precisa de um hash lento como o das senhas.
"""

from __future__ import annotations

import hashlib
import secrets

from app.database import db_session

PREFIXO = "dp_"


class ChaveInvalida(ValueError):
    pass


def _hash(chave: str) -> str:
    return hashlib.sha256(chave.encode("utf-8")).hexdigest()


def criar_chave(user_id: int, nome: str, admin_id: int) -> str:
    """Devolve a chave em texto. É a única vez que ela existe fora do sistema do cliente."""
    chave = PREFIXO + secrets.token_urlsafe(32)
    with db_session() as conn:
        dono = conn.execute("SELECT status FROM users WHERE id = %s", (user_id,)).fetchone()
        if dono is None or dono["status"] != "aprovado":
            raise ChaveInvalida("Escolha um cliente com cadastro aprovado.")
        conn.execute(
            "INSERT INTO api_chaves (user_id, nome, prefixo, chave_hash, criada_por) VALUES (%s, %s, %s, %s, %s)",
            (user_id, nome.strip()[:80], chave[:10], _hash(chave), admin_id),
        )
    return chave


def revogar_chave(chave_id: int) -> None:
    """Definitivo: para voltar a usar, gere uma chave nova."""
    with db_session() as conn:
        conn.execute(
            "UPDATE api_chaves SET revogada_em = timezone('utc', now()) WHERE id = %s AND revogada_em IS NULL",
            (chave_id,),
        )


def autenticar(chave: str) -> tuple[dict, int] | None:
    """(usuário dono, id da chave), ou None se a chave não vale ou o cadastro não está aprovado."""
    if not chave.startswith(PREFIXO):
        return None
    with db_session() as conn:
        registro = conn.execute(
            """
            UPDATE api_chaves k SET ultimo_uso_em = timezone('utc', now())
            FROM users u
            WHERE k.chave_hash = %s AND k.revogada_em IS NULL AND u.id = k.user_id AND u.status = 'aprovado'
            RETURNING k.id AS chave_id, k.user_id
            """,
            (_hash(chave),),
        ).fetchone()
        if registro is None:
            return None
        user = conn.execute("SELECT * FROM users WHERE id = %s", (registro["user_id"],)).fetchone()
    return dict(user), registro["chave_id"]


def listar_chaves() -> list[dict]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT k.id, k.nome, k.prefixo, k.created_at, k.ultimo_uso_em, k.revogada_em,
                   u.name AS cliente_nome, u.email AS cliente_email, u.credits AS cliente_creditos,
                   COUNT(c.id) FILTER (WHERE c.status <> 'erro') AS consultas,
                   COALESCE(SUM(c.custo_creditos), 0) AS creditos_usados
            FROM api_chaves k
            JOIN users u ON u.id = k.user_id
            LEFT JOIN consultas c ON c.api_chave_id = k.id
            GROUP BY k.id, u.id
            ORDER BY (k.revogada_em IS NOT NULL), k.id DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]


def clientes_aprovados() -> list[dict]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT id, name, email FROM users WHERE status = 'aprovado' ORDER BY name"
        ).fetchall()
        return [dict(row) for row in rows]


def marcar_consulta(consulta_id: int, chave_id: int) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE consultas SET api_chave_id = %s WHERE id = %s AND api_chave_id IS NULL",
            (chave_id, consulta_id),
        )


def reservar_pedido(user_id: int, referencia: str, tipo: str, valor: str) -> dict | None:
    """Reserva a referência antes de cobrar. None se é nova; senão, o pedido que já a usou."""
    with db_session() as conn:
        novo = conn.execute(
            "INSERT INTO api_pedidos (user_id, referencia, tipo, valor) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING RETURNING user_id",
            (user_id, referencia, tipo, valor),
        ).fetchone()
        if novo:
            return None
        return dict(
            conn.execute(
                "SELECT tipo, valor, consulta_id FROM api_pedidos WHERE user_id = %s AND referencia = %s",
                (user_id, referencia),
            ).fetchone()
        )


def concluir_pedido(user_id: int, referencia: str, consulta_id: int) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE api_pedidos SET consulta_id = %s WHERE user_id = %s AND referencia = %s",
            (consulta_id, user_id, referencia),
        )


def liberar_pedido(user_id: int, referencia: str) -> None:
    """Consulta que falhou não prende a referência: o cliente pode tentar de novo."""
    with db_session() as conn:
        conn.execute("DELETE FROM api_pedidos WHERE user_id = %s AND referencia = %s", (user_id, referencia))
