"""Controle do saldo de créditos na APIBrasil.

Toda resposta da APIBrasil traz o campo `balance` (saldo restante, em texto como "97,360").
Guardamos o último valor visto em `configuracoes_sistema`, para:

- bloquear uma consulta antes de cobrar o cliente quando o saldo conhecido não cobre o custo,
  evitando que o cliente pague e a consulta falhe por falta de saldo;
- avisar o admin quando o saldo estiver abaixo do mínimo configurado;
- permitir que o admin informe o saldo manualmente após uma recarga.
"""

from __future__ import annotations

from datetime import datetime

from app.database import db_session

MINIMO_PADRAO_CENTAVOS = 5000  # R$ 50,00


def parse_valor_brl(texto) -> int | None:
    """Converte valores em reais, como "97,360", "1.234,50", "97.36" ou 97.36, em centavos."""
    if texto is None:
        return None
    if isinstance(texto, (int, float)):
        return round(float(texto) * 100)
    s = str(texto).strip().replace("R$", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        # formato brasileiro: ponto separa milhar, vírgula separa decimal
        s = s.replace(".", "").replace(",", ".")
    try:
        return round(float(s) * 100)
    except ValueError:
        return None


def registrar_saldo_observado(centavos: int) -> None:
    """Grava o saldo lido em uma resposta da APIBrasil."""
    with db_session() as conn:
        conn.execute(
            """
            UPDATE configuracoes_sistema
            SET saldo_apibrasil_centavos = %s, saldo_apibrasil_atualizado_em = timezone('utc', now())
            WHERE id = 1
            """,
            (centavos,),
        )


def definir_saldo_manual(centavos: int) -> None:
    registrar_saldo_observado(centavos)


def definir_minimo(centavos: int) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE configuracoes_sistema SET saldo_minimo_apibrasil_centavos = %s WHERE id = 1",
            (centavos,),
        )


def get_saldo() -> dict:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT saldo_apibrasil_centavos, saldo_apibrasil_atualizado_em, saldo_minimo_apibrasil_centavos
            FROM configuracoes_sistema WHERE id = 1
            """
        ).fetchone()
    saldo = row["saldo_apibrasil_centavos"] if row else None
    minimo = row["saldo_minimo_apibrasil_centavos"] if row else MINIMO_PADRAO_CENTAVOS
    atualizado: datetime | None = row["saldo_apibrasil_atualizado_em"] if row else None
    return {
        "saldo_centavos": saldo,
        "atualizado_em": atualizado,
        "minimo_centavos": minimo,
        "abaixo_do_minimo": saldo is not None and saldo < minimo,
    }


def sem_saldo_para(custo_centavos: int) -> bool:
    """True quando o saldo conhecido não cobre uma consulta de `custo_centavos`.

    Sem nenhum saldo conhecido ainda (instalação nova), não bloqueia: a primeira resposta
    da APIBrasil informa o saldo.
    """
    saldo = get_saldo()["saldo_centavos"]
    return saldo is not None and saldo < custo_centavos


def mensagem_alerta_saldo() -> str | None:
    """Texto de alerta para o admin, ou None quando o saldo está adequado."""
    info = get_saldo()
    if info["saldo_centavos"] is None:
        return None
    if info["saldo_centavos"] <= 0:
        return "Saldo da APIBrasil zerado: as consultas pagas estão bloqueadas. Recarregue a conta e informe o novo saldo no Financeiro."
    if info["abaixo_do_minimo"]:
        return f"Saldo da APIBrasil baixo: R$ {info['saldo_centavos'] / 100:.2f} (mínimo configurado: R$ {info['minimo_centavos'] / 100:.2f}). Recarregue a conta."
    return None
