"""Fornecedores cadastrados pelo admin e consultas automáticas ligadas a eles.

A chave de acesso é cifrada antes de ir para o banco, com uma chave derivada de SESSION_SECRET_KEY,
e nunca volta para o navegador. Se SESSION_SECRET_KEY mudar, é preciso cadastrar as chaves de novo.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from app.consulta_types import ConsultaType
from app.database import db_session
from app.orcamento import TIPO_ID as ORCAMENTO_TIPO_ID
from app.orcamento_regras import normalizar_chassi, normalizar_placa, placa_valida
from app.saldo_apibrasil import sem_saldo_para
from app.uniao21_emissao import SERVICOS as SERVICOS_UNIAO21
from apibrasil.apiplacas import ROTAS
from apibrasil.base_nacional_v2 import APIBrasilError, sessao_apibrasil
from apibrasil.generico import MARCADORES, ConsultaGenericaService, montar_corpo

HOST_APIBRASIL = "gateway.apibrasil.io"
AUTENTICACOES = ("bearer", "header", "query")

# Cards que já têm programação própria: não se ligam a um fornecedor do painel.
TIPOS_NATIVOS = frozenset(
    {
        "base-nacional-v2", "agregados-propria", "nacional", "estadual", "gravame",
        "analitico-veicular", "veicular-agrupados", "relatorio-veicular", "leilao",
        "csv-completa", "debitos-v4", ORCAMENTO_TIPO_ID, *ROTAS, *SERVICOS_UNIAO21,
    }
)


class ConfiguracaoInvalida(ValueError):
    pass


def _cifra() -> Fernet:
    segredo = os.getenv("SESSION_SECRET_KEY")
    if not segredo:
        raise RuntimeError("SESSION_SECRET_KEY não configurado no ambiente (.env)")
    chave = hashlib.sha256(b"fornecedor-token:" + segredo.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(chave))


def cifrar(texto: str) -> str:
    return _cifra().encrypt(texto.encode("utf-8")).decode("ascii")


def decifrar(cifrado: str) -> str:
    try:
        return _cifra().decrypt(cifrado.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ConfiguracaoInvalida("A chave de acesso precisa ser cadastrada de novo no fornecedor.") from exc


def validar_base_url(url: str) -> str:
    """Só https e só endereço público: a chave não trafega aberta nem aponta para a rede interna."""
    url = url.strip().rstrip("/")
    partes = urlsplit(url)
    if partes.scheme != "https" or not partes.hostname:
        raise ConfiguracaoInvalida("O endereço da API precisa começar com https://")
    if partes.username or partes.password or partes.query or partes.fragment:
        raise ConfiguracaoInvalida("Informe o endereço sem usuário, senha, '?' ou '#'.")
    _exigir_host_publico(partes.hostname)
    return url


def _exigir_host_publico(host: str) -> None:
    try:
        enderecos = {info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
    except (socket.gaierror, UnicodeError) as exc:
        raise ConfiguracaoInvalida(f"Não encontrei o endereço {host}.") from exc
    if not all(ipaddress.ip_address(e.split("%")[0]).is_global for e in enderecos):
        raise ConfiguracaoInvalida("O endereço da API precisa ser público, não da rede interna.")


def listar_fornecedores() -> list[dict]:
    """Sem a chave de acesso, para uso nas telas."""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT f.id, f.nome, f.base_url, f.auth_tipo, f.auth_nome, f.timeout_segundos, f.ativo,
                   COUNT(t.id) AS consultas
            FROM fornecedores f
            LEFT JOIN tipos_consulta t ON t.fornecedor_id = f.id AND t.arquivado = 0
            GROUP BY f.id
            ORDER BY f.nome
            """
        ).fetchall()
        return [dict(row) for row in rows]


def get_fornecedor(fornecedor_id: int) -> dict | None:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM fornecedores WHERE id = %s", (fornecedor_id,)).fetchone()
        return dict(row) if row else None


def salvar_fornecedor(
    fornecedor_id: int | None,
    nome: str,
    base_url: str,
    auth_tipo: str,
    auth_nome: str,
    chave: str,
    timeout_segundos: int,
) -> None:
    """Cria ou edita. Na edição, chave em branco mantém a atual."""
    nome, chave, auth_nome = nome.strip(), chave.strip(), auth_nome.strip()
    if not nome:
        raise ConfiguracaoInvalida("Informe o nome do fornecedor.")
    if auth_tipo not in AUTENTICACOES:
        raise ConfiguracaoInvalida("Forma de autenticação inválida.")
    if auth_tipo == "bearer":
        auth_nome = ""
    elif not re.fullmatch(r"[A-Za-z0-9_\-]{1,60}", auth_nome):
        raise ConfiguracaoInvalida("Informe o nome do cabeçalho ou parâmetro da chave (letras, números, - e _).")
    if chave and not (chave.isascii() and chave.isprintable()):
        raise ConfiguracaoInvalida("A chave de acesso tem caracteres inválidos. Copie e cole de novo.")
    base_url = validar_base_url(base_url)
    timeout_segundos = min(max(timeout_segundos, 5), 120)

    atual = get_fornecedor(fornecedor_id) if fornecedor_id else None
    if fornecedor_id and atual is None:
        raise ConfiguracaoInvalida("Fornecedor não encontrado.")
    if not chave:
        if atual is None:
            raise ConfiguracaoInvalida("Informe a chave de acesso.")
        # Trocar o endereço mantendo a chave mandaria a chave guardada para outro servidor.
        if base_url != atual["base_url"]:
            raise ConfiguracaoInvalida("Ao mudar o endereço, informe a chave de acesso novamente.")
    token_cifrado = cifrar(chave) if chave else atual["token_cifrado"]

    valores = (nome, base_url, auth_tipo, auth_nome, token_cifrado, timeout_segundos)
    with db_session() as conn:
        if atual is None:
            conn.execute(
                "INSERT INTO fornecedores (nome, base_url, auth_tipo, auth_nome, token_cifrado, timeout_segundos) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                valores,
            )
        else:
            conn.execute(
                "UPDATE fornecedores SET nome = %s, base_url = %s, auth_tipo = %s, auth_nome = %s, "
                "token_cifrado = %s, timeout_segundos = %s WHERE id = %s",
                (*valores, fornecedor_id),
            )


def alternar_fornecedor(fornecedor_id: int) -> None:
    with db_session() as conn:
        conn.execute("UPDATE fornecedores SET ativo = 1 - ativo WHERE id = %s", (fornecedor_id,))


def validar_integracao(fornecedor_id: str, metodo: str, caminho: str, codigo: str, corpo: str):
    """Confere os campos da consulta automática. Devolve os valores prontos para gravar."""
    caminho, codigo, corpo = caminho.strip(), codigo.strip(), corpo.strip()
    metodo = metodo.upper()
    if not fornecedor_id:
        if caminho or codigo or corpo:
            raise ConfiguracaoInvalida("Escolha o fornecedor desta consulta.")
        return None, "POST", "", "", ""
    if not fornecedor_id.isdigit() or get_fornecedor(int(fornecedor_id)) is None:
        raise ConfiguracaoInvalida("Fornecedor não encontrado.")
    if metodo not in ("GET", "POST"):
        raise ConfiguracaoInvalida("Método inválido.")
    if not caminho.startswith("/") or "://" in caminho or ".." in caminho or "\\" in caminho or any(
        c.isspace() for c in caminho
    ):
        raise ConfiguracaoInvalida("O caminho precisa começar com / e não pode ter espaços, '..' ou outro endereço.")

    if metodo == "GET":
        if not any(m in caminho for m in MARCADORES):
            raise ConfiguracaoInvalida("No GET, coloque {placa} no caminho, onde a placa deve entrar.")
        corpo = ""
    elif corpo:
        try:
            interpretado = json.loads(corpo)
        except ValueError as exc:
            raise ConfiguracaoInvalida("O corpo personalizado não é um JSON válido.") from exc
        if not isinstance(interpretado, dict):
            raise ConfiguracaoInvalida("O corpo personalizado precisa ser um objeto JSON, entre { }.")
        marcador = "\x00"
        enviado = json.dumps(montar_corpo(codigo, corpo, marcador))
        if json.dumps(marcador)[1:-1] not in enviado and not any(m in caminho for m in MARCADORES):
            raise ConfiguracaoInvalida("Coloque {placa} no corpo, onde a placa deve entrar.")
    elif not codigo:
        raise ConfiguracaoInvalida("Informe o código da API.")
    return int(fornecedor_id), metodo, caminho, codigo, corpo


def pendencia(tipo) -> str | None:
    """Por que um card automático criado pelo painel ainda não pode ser executado, ou None."""
    if tipo.manual or tipo.id in TIPOS_NATIVOS:
        return None
    if not tipo.fornecedor_id:
        return "Falta escolher o fornecedor e informar a API desta consulta."
    fornecedor = get_fornecedor(tipo.fornecedor_id)
    if fornecedor is None or not fornecedor["ativo"]:
        return "O fornecedor desta consulta está desativado."
    try:
        decifrar(fornecedor["token_cifrado"])
    except ConfiguracaoInvalida as exc:
        return str(exc)
    return None


def normalizar_valor(tipo, valor: str) -> str:
    """Valida o que o cliente digitou, antes de cobrar e de montar a chamada."""
    campo = tipo.campo_label.strip().lower()
    if campo == "placa":
        valor = normalizar_placa(valor)
        if not placa_valida(valor):
            raise ConfiguracaoInvalida("Placa inválida.")
    elif campo == "chassi":
        valor = normalizar_chassi(valor)
        if not valor:
            raise ConfiguracaoInvalida("Chassi inválido: precisa ter 17 caracteres.")
    else:
        valor = valor.strip().upper()
        if not re.fullmatch(r"[A-Z0-9 ./\-]{1,40}", valor) or ".." in valor or valor in (".", "/"):
            raise ConfiguracaoInvalida(f"{tipo.campo_label}: use só letras, números, espaço, ponto, traço ou barra.")
    return valor


def sem_saldo_fornecedor(tipo: ConsultaType) -> bool:
    """Só a APIBrasil informa saldo; para os demais fornecedores não há como saber antes."""
    fornecedor = get_fornecedor(tipo.fornecedor_id) if tipo.fornecedor_id else None
    if fornecedor is None or urlsplit(fornecedor["base_url"]).hostname != HOST_APIBRASIL:
        return False
    return sem_saldo_para(tipo.custo_apibrasil_centavos)


def consultar(tipo: ConsultaType, valor: str) -> dict:
    """Executa a consulta no fornecedor. Todo erro sai como APIBrasilError, para estornar o cliente."""
    motivo = pendencia(tipo)
    if motivo:
        raise APIBrasilError(motivo, status_code=503)
    fornecedor = get_fornecedor(tipo.fornecedor_id)
    host = urlsplit(fornecedor["base_url"]).hostname
    try:
        # Conferido de novo na hora de chamar: o DNS do endereço pode ter mudado.
        _exigir_host_publico(host)
    except ConfiguracaoInvalida as exc:
        raise APIBrasilError("Falha de conexão com o fornecedor", status_code=0) from exc
    service = ConsultaGenericaService(
        base_url=fornecedor["base_url"],
        auth_tipo=fornecedor["auth_tipo"],
        auth_nome=fornecedor["auth_nome"],
        chave=decifrar(fornecedor["token_cifrado"]),
        timeout=fornecedor["timeout_segundos"],
        http_client=sessao_apibrasil() if host == HOST_APIBRASIL else None,
    )
    return service.consultar(tipo.api_metodo, tipo.api_caminho, tipo.api_codigo, tipo.api_corpo, valor)
