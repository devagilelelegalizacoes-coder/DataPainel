"""Pedidos de assinatura por link: guarda, ordem dos signatários, prazos e registro de acessos.

Nome, CPF e PDFs ficam cifrados no banco com a chave ASSINATURA_CHAVE. Sem a chave o recurso fica
desligado: nada é gravado em texto aberto.
"""

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet

from app.database import db_session

DIAS_VALIDADE = 7
DIAS_APAGAR_ABANDONADOS = 30
MAX_TENTATIVAS = 5
MINUTOS_BLOQUEIO = 15
MAX_SIGNATARIOS = 2


class AssinaturaError(Exception):
    """Mensagem que pode ser mostrada ao usuário."""


def agora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _cofre() -> Fernet:
    chave = os.getenv("ASSINATURA_CHAVE", "").strip()
    try:
        return Fernet(chave)
    except ValueError:
        raise AssinaturaError(
            "A coleta de assinaturas está desligada: o administrador precisa configurar ASSINATURA_CHAVE no servidor."
        ) from None


def configurado() -> bool:
    try:
        _cofre()
    except AssinaturaError:
        return False
    return True


def cifrar(dados: bytes) -> bytes:
    return _cofre().encrypt(dados)


def decifrar(dados: bytes) -> bytes:
    return _cofre().decrypt(bytes(dados))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cpf_valido(cpf: str) -> bool:
    if len(cpf) != 11 or not cpf.isdigit() or cpf == cpf[0] * 11:
        return False
    for tamanho in (9, 10):
        soma = sum(int(d) * peso for d, peso in zip(cpf[:tamanho], range(tamanho + 1, 1, -1)))
        if int(cpf[tamanho]) != soma * 10 % 11 % 10:
            return False
    return True


def so_digitos(texto: str) -> str:
    return "".join(c for c in texto if c.isdigit())


def registrar_evento(conn, pedido_id: int, evento: str, ator: str, ip: str | None = None) -> None:
    conn.execute(
        "INSERT INTO assinatura_eventos (pedido_id, evento, ator, ip) VALUES (%s, %s, %s, %s)",
        (pedido_id, evento, ator, ip),
    )


def anotar(pedido_id: int, evento: str, ator: str, ip: str | None = None) -> None:
    with db_session() as conn:
        registrar_evento(conn, pedido_id, evento, ator, ip)


def criar_pedido(user_id: int, titulo: str, pdf: bytes, signatarios: list[tuple[str, str]], ip: str | None) -> int:
    """`signatarios` é uma lista de (nome, cpf) na ordem em que devem assinar."""
    token = secrets.token_urlsafe(32)
    with db_session() as conn:
        pedido_id = conn.execute(
            """INSERT INTO assinatura_pedidos (user_id, titulo, token_hash, token_cifrado, expira_em)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (user_id, titulo, _hash_token(token), cifrar(token.encode()), agora() + timedelta(days=DIAS_VALIDADE)),
        ).fetchone()["id"]
        for ordem, (nome, cpf) in enumerate(signatarios, start=1):
            conn.execute(
                "INSERT INTO assinatura_signatarios (pedido_id, ordem, nome_cifrado, cpf_cifrado) VALUES (%s, %s, %s, %s)",
                (pedido_id, ordem, cifrar(nome.encode()), cifrar(cpf.encode())),
            )
        conn.execute(
            "INSERT INTO assinatura_arquivos (pedido_id, conteudo) VALUES (%s, %s)", (pedido_id, cifrar(pdf))
        )
        registrar_evento(conn, pedido_id, "Pedido criado", f"usuário {user_id}", ip)
    return pedido_id


def _montar(conn, pedido: dict) -> dict:
    pedido = dict(pedido)
    pedido["token"] = decifrar(pedido["token_cifrado"]).decode()
    signatarios = conn.execute(
        "SELECT * FROM assinatura_signatarios WHERE pedido_id = %s ORDER BY ordem", (pedido["id"],)
    ).fetchall()
    pedido["signatarios"] = [
        {**s, "nome": decifrar(s["nome_cifrado"]).decode(), "cpf": decifrar(s["cpf_cifrado"]).decode()}
        for s in signatarios
    ]
    pedido["vez"] = next((s for s in pedido["signatarios"] if s["status"] != "assinado"), None)
    pedido["expirado"] = pedido["status"] == "aberto" and pedido["expira_em"] < agora()
    return pedido


def buscar_pedido(pedido_id: int) -> dict | None:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM assinatura_pedidos WHERE id = %s", (pedido_id,)).fetchone()
        return _montar(conn, row) if row else None


def buscar_por_token(token: str) -> dict | None:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM assinatura_pedidos WHERE token_hash = %s", (_hash_token(token),)
        ).fetchone()
        return _montar(conn, row) if row else None


def listar_pedidos(user_id: int | None) -> list[dict]:
    """user_id None lista os pedidos de todos (administrador)."""
    with db_session() as conn:
        rows = conn.execute(
            """SELECT * FROM assinatura_pedidos WHERE (%(u)s::int IS NULL OR user_id = %(u)s::int)
               ORDER BY id DESC LIMIT 200""",
            {"u": user_id},
        ).fetchall()
        return [_montar(conn, row) for row in rows]


def identificar(pedido: dict, cpf: str, ip: str | None) -> dict:
    """Confere o CPF digitado no link. Erros seguidos bloqueiam o link por alguns minutos."""
    cpf = so_digitos(cpf)
    with db_session() as conn:
        atual = conn.execute(
            "SELECT tentativas, bloqueado_ate FROM assinatura_pedidos WHERE id = %s FOR UPDATE", (pedido["id"],)
        ).fetchone()
        if atual["bloqueado_ate"] and atual["bloqueado_ate"] > agora():
            raise AssinaturaError(f"Muitas tentativas. Aguarde {MINUTOS_BLOQUEIO} minutos.")
        achado = next((s for s in pedido["signatarios"] if hmac.compare_digest(s["cpf"], cpf)), None)
        if achado:
            conn.execute("UPDATE assinatura_pedidos SET tentativas = 0 WHERE id = %s", (pedido["id"],))
            registrar_evento(conn, pedido["id"], "Link aberto", f"signatário {achado['ordem']}", ip)
            return achado
        tentativas = atual["tentativas"] + 1
        bloqueio = agora() + timedelta(minutes=MINUTOS_BLOQUEIO) if tentativas >= MAX_TENTATIVAS else None
        conn.execute(
            "UPDATE assinatura_pedidos SET tentativas = %s, bloqueado_ate = %s WHERE id = %s",
            (0 if bloqueio else tentativas, bloqueio, pedido["id"]),
        )
        registrar_evento(conn, pedido["id"], "CPF não confere", "visitante", ip)
    # Fora da transação: a exceção não pode desfazer a contagem de tentativas.
    raise AssinaturaError("CPF não confere com este link.")


def arquivo_atual(pedido_id: int) -> bytes:
    """Última versão aceita ou em análise (o original, se ninguém enviou)."""
    with db_session() as conn:
        row = conn.execute(
            "SELECT conteudo FROM assinatura_arquivos WHERE pedido_id = %s ORDER BY id DESC LIMIT 1", (pedido_id,)
        ).fetchone()
    if not row:
        raise AssinaturaError("O arquivo deste pedido foi apagado.")
    return decifrar(row["conteudo"])


def aceitar(pedido: dict, signatario: dict, ip: str | None) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE assinatura_signatarios SET aceito_em = %s WHERE id = %s AND aceito_em IS NULL",
            (agora(), signatario["id"]),
        )
        registrar_evento(conn, pedido["id"], "Leu e concordou", f"signatário {signatario['ordem']}", ip)


def _concluir_se_completo(conn, pedido_id: int) -> None:
    conn.execute(
        """UPDATE assinatura_pedidos SET status = 'concluido', concluido_em = %s
           WHERE id = %s AND NOT EXISTS (
               SELECT 1 FROM assinatura_signatarios WHERE pedido_id = %s AND status <> 'assinado')""",
        (agora(), pedido_id, pedido_id),
    )


def salvar_envio(pedido: dict, signatario: dict, pdf: bytes, status: str, observacao: str, ip: str | None) -> None:
    with db_session() as conn:
        # Condicional ao status para dois envios simultâneos não gravarem duas versões.
        mudou = conn.execute(
            """UPDATE assinatura_signatarios SET status = %s, assinado_em = %s, observacao = %s
               WHERE id = %s AND status = 'pendente' RETURNING id""",
            (status, agora(), observacao, signatario["id"]),
        ).fetchone()
        if not mudou:
            raise AssinaturaError("Este documento já foi enviado.")
        conn.execute(
            "INSERT INTO assinatura_arquivos (pedido_id, signatario_id, conteudo) VALUES (%s, %s, %s)",
            (pedido["id"], signatario["id"], cifrar(pdf)),
        )
        registrar_evento(conn, pedido["id"], f"PDF assinado recebido ({status})", f"signatário {signatario['ordem']}", ip)
        _concluir_se_completo(conn, pedido["id"])


def decidir_analise(pedido: dict, signatario_id: int, aprovar: bool, ator: str, ip: str | None) -> None:
    with db_session() as conn:
        mudou = conn.execute(
            """UPDATE assinatura_signatarios SET status = %s
               WHERE id = %s AND pedido_id = %s AND status = 'em_analise' RETURNING ordem""",
            ("assinado" if aprovar else "pendente", signatario_id, pedido["id"]),
        ).fetchone()
        if not mudou:
            return
        if not aprovar:
            conn.execute(
                "DELETE FROM assinatura_arquivos WHERE pedido_id = %s AND signatario_id = %s",
                (pedido["id"], signatario_id),
            )
        acao = "aprovada" if aprovar else "recusada"
        registrar_evento(conn, pedido["id"], f"Assinatura {mudou['ordem']} {acao} manualmente", ator, ip)
        _concluir_se_completo(conn, pedido["id"])


def renovar(pedido_id: int, ator: str, ip: str | None) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE assinatura_pedidos SET expira_em = %s, status = 'aberto' WHERE id = %s AND status <> 'concluido'",
            (agora() + timedelta(days=DIAS_VALIDADE), pedido_id),
        )
        registrar_evento(conn, pedido_id, "Link renovado", ator, ip)


def cancelar(pedido_id: int, ator: str, ip: str | None) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE assinatura_pedidos SET status = 'cancelado' WHERE id = %s AND status = 'aberto'", (pedido_id,)
        )
        registrar_evento(conn, pedido_id, "Link cancelado", ator, ip)


def apagar(pedido_id: int, ator: str, ip: str | None) -> None:
    """Apaga arquivos e dados pessoais. O registro de acessos permanece."""
    with db_session() as conn:
        conn.execute("DELETE FROM assinatura_pedidos WHERE id = %s", (pedido_id,))
        registrar_evento(conn, pedido_id, "Pedido apagado", ator, ip)


def limpar_abandonados() -> None:
    """Apaga pedidos nunca concluídos, 30 dias depois de o link vencer."""
    limite = agora() - timedelta(days=DIAS_APAGAR_ABANDONADOS)
    with db_session() as conn:
        rows = conn.execute(
            "DELETE FROM assinatura_pedidos WHERE status <> 'concluido' AND expira_em < %s RETURNING id", (limite,)
        ).fetchall()
        for row in rows:
            registrar_evento(conn, row["id"], "Apagado por abandono", "sistema")


def eventos(pedido_id: int) -> list[dict]:
    with db_session() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM assinatura_eventos WHERE pedido_id = %s ORDER BY id", (pedido_id,)
            ).fetchall()
        ]
