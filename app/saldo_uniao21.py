"""Controle do saldo de créditos na União 21.

Diferente da APIBrasil, a União 21 não traz o saldo em toda resposta: ele vem em `GET /uniao21/saldo`
(e em `/uniao21/financeiro`). O formato exato desse campo ainda não foi confirmado com uma chamada
autenticada, então `extrair_saldo_centavos()` procura as chaves mais comuns. Quando nenhuma aparece,
o admin informa o saldo manualmente no Financeiro.

Guardamos o valor em `configuracoes_sistema` (colunas `saldo_uniao21_*`), para:
- avisar o admin quando o saldo estiver abaixo do mínimo configurado;
- bloquear uma emissão ou consulta antes de cobrar o cliente, quando o saldo conhecido não cobre o custo
  (`sem_saldo_para`, pronto para ser usado quando os tipos de consulta da União 21 forem criados).
"""

from __future__ import annotations

from datetime import datetime

from app.database import db_session
from app.saldo_apibrasil import parse_valor_brl

MINIMO_PADRAO_CENTAVOS = 5000  # R$ 50,00

# Chaves que a União 21 pode usar para o saldo, na raiz da resposta ou dentro de "data".
CHAVES_SALDO = ("saldo", "balance", "saldo_atual", "saldo_disponivel", "valor_saldo")


class SaldoNaoEncontrado(Exception):
    """A resposta da União 21 não trouxe um campo de saldo reconhecível."""


def extrair_saldo_centavos(body) -> int | None:
    """Procura o saldo numa resposta da União 21 e devolve em centavos, ou None se não achar."""
    if not isinstance(body, dict):
        return None
    fontes = [body]
    if isinstance(body.get("data"), dict):
        fontes.append(body["data"])
    for fonte in fontes:
        for chave in CHAVES_SALDO:
            valor = fonte.get(chave)
            if valor is None or isinstance(valor, (dict, list, bool)):
                continue
            centavos = parse_valor_brl(valor)
            if centavos is not None:
                return centavos
    return None


def registrar_saldo_observado(centavos: int) -> None:
    with db_session() as conn:
        conn.execute(
            """
            UPDATE configuracoes_sistema
            SET saldo_uniao21_centavos = %s, saldo_uniao21_atualizado_em = timezone('utc', now())
            WHERE id = 1
            """,
            (centavos,),
        )


def definir_saldo_manual(centavos: int) -> None:
    registrar_saldo_observado(centavos)


def definir_minimo(centavos: int) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE configuracoes_sistema SET saldo_minimo_uniao21_centavos = %s WHERE id = 1",
            (centavos,),
        )


def atualizar_saldo_da_api() -> int:
    """Consulta o saldo na União 21, grava e devolve o valor em centavos.

    Levanta RuntimeError (configuração ausente), APIBrasilError (falha da API) ou
    SaldoNaoEncontrado (resposta sem campo de saldo reconhecível).
    """
    from apibrasil.uniao21 import Uniao21Service

    centavos = extrair_saldo_centavos(Uniao21Service.from_env().saldo())
    if centavos is None:
        raise SaldoNaoEncontrado(
            "A União 21 respondeu sem um campo de saldo reconhecível. Informe o saldo manualmente."
        )
    registrar_saldo_observado(centavos)
    return centavos


def get_saldo() -> dict:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT saldo_uniao21_centavos, saldo_uniao21_atualizado_em, saldo_minimo_uniao21_centavos
            FROM configuracoes_sistema WHERE id = 1
            """
        ).fetchone()
    saldo = row["saldo_uniao21_centavos"] if row else None
    minimo = row["saldo_minimo_uniao21_centavos"] if row else MINIMO_PADRAO_CENTAVOS
    atualizado: datetime | None = row["saldo_uniao21_atualizado_em"] if row else None
    return {
        "saldo_centavos": saldo,
        "atualizado_em": atualizado,
        "minimo_centavos": minimo,
        "abaixo_do_minimo": saldo is not None and saldo < minimo,
    }


def sem_saldo_para(custo_centavos: int) -> bool:
    """True quando o saldo conhecido não cobre uma operação de `custo_centavos`.

    Sem saldo conhecido ainda, não bloqueia.
    """
    saldo = get_saldo()["saldo_centavos"]
    return saldo is not None and saldo < custo_centavos


def mensagem_alerta_saldo() -> str | None:
    """Texto de alerta para o admin, ou None quando o saldo está adequado."""
    info = get_saldo()
    if info["saldo_centavos"] is None:
        return None
    if info["saldo_centavos"] <= 0:
        return "Saldo da União 21 zerado: as operações pagas estão bloqueadas. Recarregue a conta e informe o novo saldo no Financeiro."
    if info["abaixo_do_minimo"]:
        return f"Saldo da União 21 baixo: R$ {info['saldo_centavos'] / 100:.2f} (mínimo configurado: R$ {info['minimo_centavos'] / 100:.2f}). Recarregue a conta."
    return None
