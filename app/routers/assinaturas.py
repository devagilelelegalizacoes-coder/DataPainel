"""Coleta de assinatura gov.br por link.

/assinaturas é o painel de quem pede (login obrigatório). /assinar/{token} é a tela do cliente, sem
login: além do link, pede o CPF. O sistema nunca pede nem vê a senha do gov.br.
"""

import os
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app import assinaturas as servico
from app.assinatura_verificacao import pdf_utilizavel, verificar
from app.auth import get_current_user
from app.documentos import DocumentoInvalidoError, ler_documento_sync, resposta_documento
from app.templates import templates

router = APIRouter()

ASSINADOR_URL = "https://assinador.iti.br"
SESSAO = "assinatura"
# O endereço do link é um segredo: não vai em Referer, cache nem buscador.
CABECALHOS_PRIVADOS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _link(request: Request, token: str) -> str:
    base = (os.getenv("APP_BASE_URL") or str(request.base_url)).rstrip("/")
    return f"{base}/assinar/{token}"


def _usuario(request: Request) -> dict | None:
    user = get_current_user(request)
    return user if user and user["status"] == "aprovado" else None


def _meu_pedido(user: dict, pedido_id: int) -> dict:
    pedido = servico.buscar_pedido(pedido_id)
    # 404 também para pedido alheio, para não revelar que existe.
    if not pedido or (pedido["user_id"] != user["id"] and not user["is_admin"]):
        raise HTTPException(status_code=404, detail="Pedido não encontrado")
    return pedido


def _painel(request: Request, user: dict, erro: str | None = None):
    pedidos = []
    if servico.configurado():
        servico.limpar_abandonados()
        pedidos = servico.listar_pedidos(None if user["is_admin"] else user["id"])
    elif erro is None:
        erro = "A coleta de assinaturas está desligada: o administrador precisa configurar ASSINATURA_CHAVE no servidor."
    return templates.TemplateResponse(
        request, "assinaturas.html",
        {"user": user, "pedidos": pedidos, "erro": erro, "ligado": servico.configurado()},
    )


@router.get("/assinaturas", response_class=HTMLResponse)
def painel(request: Request):
    user = _usuario(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    return _painel(request, user)


@router.post("/assinaturas", response_class=HTMLResponse)
async def criar(
    request: Request,
    titulo: str = Form(...),
    nome_1: str = Form(...),
    cpf_1: str = Form(...),
    nome_2: str = Form(""),
    cpf_2: str = Form(""),
    documento: UploadFile = File(...),
):
    return await run_in_threadpool(_criar, request, titulo, [(nome_1, cpf_1), (nome_2, cpf_2)], documento)


def _criar(request: Request, titulo: str, informados: list, documento: UploadFile):
    user = _usuario(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    signatarios = []
    for posicao, (nome, cpf) in enumerate(informados, start=1):
        nome, cpf = nome.strip()[:120], servico.so_digitos(cpf)
        if posicao > 1 and not nome and not cpf:
            continue
        if not nome or not servico.cpf_valido(cpf):
            return _painel(request, user, f"Confira o nome e o CPF da pessoa {posicao}.")
        signatarios.append((nome, cpf))
    if len({cpf for _, cpf in signatarios}) != len(signatarios):
        return _painel(request, user, "As duas pessoas precisam ter CPFs diferentes.")
    try:
        conteudo, tipo = ler_documento_sync(documento)
        if tipo != "application/pdf":
            return _painel(request, user, "Envie o documento em PDF.")
        problema = pdf_utilizavel(conteudo)
        if problema:
            return _painel(request, user, problema)
        pedido_id = servico.criar_pedido(
            user["id"], titulo.strip()[:120] or "Documento", conteudo, signatarios, _ip(request)
        )
    except (DocumentoInvalidoError, servico.AssinaturaError) as exc:
        return _painel(request, user, str(exc))
    return RedirectResponse(url=f"/assinaturas/{pedido_id}", status_code=303)


@router.get("/assinaturas/{pedido_id}", response_class=HTMLResponse)
def detalhe(request: Request, pedido_id: int):
    user = _usuario(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    pedido = _meu_pedido(user, pedido_id)
    link = _link(request, pedido["token"])
    mensagem = f"Olá! Segue o link para assinar o documento \"{pedido['titulo']}\" com a sua conta gov.br: {link}"
    return templates.TemplateResponse(
        request, "assinatura_detalhe.html",
        {
            "user": user, "pedido": pedido, "link": link,
            "whatsapp": "https://wa.me/?text=" + quote(mensagem),
            "eventos": servico.eventos(pedido_id),
        },
    )


@router.get("/assinaturas/{pedido_id}/arquivo")
def baixar(request: Request, pedido_id: int):
    user = _usuario(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    pedido = _meu_pedido(user, pedido_id)
    servico.anotar(pedido_id, "Arquivo baixado no painel", f"usuário {user['id']}", _ip(request))
    return resposta_documento(servico.arquivo_atual(pedido_id), f"{pedido['titulo']}.pdf", baixar=True)


@router.post("/assinaturas/{pedido_id}/{acao}")
def acao_do_painel(request: Request, pedido_id: int, acao: str, signatario_id: int = Form(0)):
    user = _usuario(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    pedido = _meu_pedido(user, pedido_id)
    ator, ip = f"usuário {user['id']}", _ip(request)
    if acao == "renovar":
        servico.renovar(pedido_id, ator, ip)
    elif acao == "cancelar":
        servico.cancelar(pedido_id, ator, ip)
    elif acao == "apagar":
        servico.apagar(pedido_id, ator, ip)
        return RedirectResponse(url="/assinaturas", status_code=303)
    elif acao in ("aprovar", "recusar"):
        # Quem criou o pedido (ou o administrador) confere no validar.iti.gov.br e decide.
        servico.decidir_analise(pedido, signatario_id, acao == "aprovar", ator, ip)
    else:
        raise HTTPException(status_code=404)
    return RedirectResponse(url=f"/assinaturas/{pedido_id}", status_code=303)


# ------------------------------------------------------------------ tela do cliente


def _pedido_do_link(token: str) -> dict | None:
    if not servico.configurado():
        return None
    pedido = servico.buscar_por_token(token)
    if not pedido or pedido["status"] == "cancelado" or pedido["expira_em"] < servico.agora():
        return None
    return pedido


def _identificado(request: Request, pedido: dict) -> dict | None:
    sessao = request.session.get(SESSAO) or {}
    if sessao.get("pedido") != pedido["id"]:
        return None
    return next((s for s in pedido["signatarios"] if s["id"] == sessao.get("signatario")), None)


def _pagina(request: Request, token: str, pedido: dict | None, erro: str | None = None):
    signatario = _identificado(request, pedido) if pedido else None
    resposta = templates.TemplateResponse(
        request, "assinar.html",
        {
            "pedido": pedido, "eu": signatario, "token": token, "erro": erro, "assinador": ASSINADOR_URL,
            "minha_vez": bool(signatario and pedido["vez"] and pedido["vez"]["id"] == signatario["id"]),
        },
        status_code=200 if pedido else 404,
    )
    resposta.headers.update(CABECALHOS_PRIVADOS)
    return resposta


@router.get("/assinar/{token}", response_class=HTMLResponse)
def tela_cliente(request: Request, token: str):
    return _pagina(request, token, _pedido_do_link(token))


@router.post("/assinar/{token}/entrar", response_class=HTMLResponse)
def entrar(request: Request, token: str, cpf: str = Form(...)):
    pedido = _pedido_do_link(token)
    if not pedido:
        return _pagina(request, token, None)
    try:
        signatario = servico.identificar(pedido, cpf, _ip(request))
    except servico.AssinaturaError as exc:
        return _pagina(request, token, pedido, str(exc))
    request.session[SESSAO] = {"pedido": pedido["id"], "signatario": signatario["id"]}
    return RedirectResponse(url=f"/assinar/{token}", status_code=303)


@router.get("/assinar/{token}/documento")
def documento_do_cliente(request: Request, token: str, baixar: bool = False):
    pedido = _pedido_do_link(token)
    signatario = _identificado(request, pedido) if pedido else None
    # Antes da vez, a pessoa não recebe o arquivo (ele pode ainda mudar).
    if not signatario or (pedido["vez"] and signatario["status"] == "pendente" and pedido["vez"]["id"] != signatario["id"]):
        return RedirectResponse(url=f"/assinar/{token}", status_code=303)
    servico.anotar(
        pedido["id"], "Documento baixado" if baixar else "Documento visualizado",
        f"signatário {signatario['ordem']}", _ip(request),
    )
    resposta = resposta_documento(servico.arquivo_atual(pedido["id"]), f"{pedido['titulo']}.pdf", baixar=baixar)
    resposta.headers.update(CABECALHOS_PRIVADOS)
    return resposta


@router.post("/assinar/{token}/aceite")
def aceite(request: Request, token: str, concordo: str = Form("")):
    pedido = _pedido_do_link(token)
    signatario = _identificado(request, pedido) if pedido else None
    if signatario and concordo and pedido["vez"] and pedido["vez"]["id"] == signatario["id"]:
        servico.aceitar(pedido, signatario, _ip(request))
    return RedirectResponse(url=f"/assinar/{token}", status_code=303)


@router.post("/assinar/{token}/enviar", response_class=HTMLResponse)
async def enviar(request: Request, token: str, documento: UploadFile = File(...)):
    # A conferência do PDF é pesada e síncrona: roda fora do laço de eventos.
    return await run_in_threadpool(_receber, request, token, documento)


def _receber(request: Request, token: str, documento: UploadFile):
    pedido = _pedido_do_link(token)
    signatario = _identificado(request, pedido) if pedido else None
    vez = signatario and pedido["vez"] and pedido["vez"]["id"] == signatario["id"]
    if not vez or signatario["status"] != "pendente" or not signatario["aceito_em"]:
        return RedirectResponse(url=f"/assinar/{token}", status_code=303)
    try:
        conteudo, tipo = ler_documento_sync(documento)
        if tipo != "application/pdf":
            return _pagina(request, token, pedido, "Envie o arquivo PDF assinado, não uma foto ou captura de tela.")
        resultado = verificar(conteudo, servico.arquivo_atual(pedido["id"]), signatario["cpf"])
        if resultado.status == "recusado":
            servico.anotar(pedido["id"], "PDF recusado", f"signatário {signatario['ordem']}", _ip(request))
            return _pagina(request, token, pedido, resultado.mensagem)
        servico.salvar_envio(pedido, signatario, conteudo, resultado.status, resultado.mensagem, _ip(request))
    except (DocumentoInvalidoError, servico.AssinaturaError) as exc:
        return _pagina(request, token, pedido, str(exc))
    return RedirectResponse(url=f"/assinar/{token}", status_code=303)
