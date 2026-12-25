"""API do sistema para os despachantes credenciados (/api/v1) e a área dela no painel (/admin/api).

A cobrança é a mesma do site: as duas portas passam por `executar_consulta`.
"""

from __future__ import annotations

import gzip
import json
import os

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app import api_chaves, fornecedores
from app.auth import get_current_user, get_user_by_id
from app.consulta_formatter import dados_visiveis
from app.consulta_types import get_consulta_type, listar_consulta_types
from app.credits import get_anexo, get_consulta
from app.documentos import resposta_documento
from app.orcamento import TIPO_ID as ORCAMENTO_TIPO_ID
from app.orcamento_regras import normalizar_placa, placa_valida
from app.pdf_report import gerar_pdf_consulta
from app.pricing import resolver_custo
from app.routers.admin import _exigir_admin
from app.routers.consultas import ConsultaRecusada, executar_consulta
from app.templates import templates
from app.uniao21_emissao import SERVICOS as SERVICOS_UNIAO21
from app.uniao21_emissao import atualizar as atualizar_uniao21

router = APIRouter()
_bearer = HTTPBearer(auto_error=False, description="Chave gerada pelo administrador em Admin > API")

STATUS_POR_MOTIVO = {"entrada": 422, "saldo": 402, "indisponivel": 503, "fornecedor": 502}


def _autenticado(credenciais: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> tuple[dict, int]:
    acesso = api_chaves.autenticar(credenciais.credentials) if credenciais else None
    if acesso is None:
        raise HTTPException(
            status_code=401, detail="Chave de API ausente, inválida ou revogada.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return acesso


def _oferecida(tipo, user: dict) -> bool:
    """Pela API só entram consultas automáticas, sem envio de documentos."""
    return bool(
        tipo.disponivel
        and not tipo.manual
        and not tipo.lista_documentos_exigidos
        and tipo.id != ORCAMENTO_TIPO_ID
        and tipo.visivel_para(user["tipo_profissional"])
        and fornecedores.pendencia(tipo) is None
    )


def _pede_renavam(tipo) -> bool:
    servico = SERVICOS_UNIAO21.get(tipo.id)
    return bool(servico and servico.pede_renavam)


@router.get("/api/v1/saldo", tags=["API"])
def api_saldo(acesso=Depends(_autenticado)):
    user, _ = acesso
    return {"cliente": user["name"], "creditos": user["credits"]}


@router.get("/api/v1/tipos", tags=["API"])
def api_tipos(acesso=Depends(_autenticado)):
    user, _ = acesso
    return {
        "tipos": [
            {
                "tipo": t.id,
                "nome": t.nome,
                "descricao": t.descricao,
                "preco_creditos": resolver_custo(user, t),
                "campo": t.campo_label,
                "pede_renavam": _pede_renavam(t),
            }
            for t in listar_consulta_types(apenas_disponiveis=True)
            if _oferecida(t, user)
        ]
    }


def _consulta_json(consulta: dict) -> dict:
    """O mesmo que o cliente vê no site: sem dados da conta do fornecedor e com CPF/CNPJ mascarado."""
    pronta = consulta["status"] == "sucesso"
    resultado = json.loads(consulta["resultado_json"]) if pronta and consulta["resultado_json"] else None
    return {
        "id": consulta["id"],
        "tipo": consulta["tipo"],
        "valor": consulta["placa"],
        "status": consulta["status"],
        "creditos_cobrados": consulta["custo_creditos"],
        "criada_em": consulta["created_at"].isoformat() + "Z",
        "erro": consulta["erro_mensagem"],
        "resultado": dados_visiveis(resultado),
        "tem_pdf": pronta and bool(consulta["resultado_json"] or consulta["anexo_nome"]),
    }


class PedidoConsulta(BaseModel):
    tipo: str = Field(max_length=100)
    valor: str = Field(min_length=1, max_length=40, description="Placa (ou chassi, conforme o tipo)")
    renavam: str = Field("", max_length=20)


@router.post("/api/v1/consultas", status_code=201, tags=["API"])
def api_consultar(
    pedido: PedidoConsulta,
    acesso=Depends(_autenticado),
    referencia: str | None = Header(None, alias="Idempotency-Key", max_length=100),
):
    user, chave_id = acesso
    tipo = get_consulta_type(pedido.tipo)
    if tipo is None or not _oferecida(tipo, user):
        raise HTTPException(status_code=404, detail="Consulta não disponível pela API. Veja GET /api/v1/tipos.")

    valor = pedido.valor.strip().upper()
    if tipo.campo_label.strip().lower() == "placa":
        valor = normalizar_placa(valor)
        if not placa_valida(valor):
            raise HTTPException(status_code=422, detail="Placa inválida. Nenhum crédito foi cobrado.")

    if referencia:
        anterior = api_chaves.reservar_pedido(user["id"], referencia, tipo.id, valor)
        if anterior is not None:
            if (anterior["tipo"], anterior["valor"]) != (tipo.id, valor):
                raise HTTPException(status_code=422, detail="Idempotency-Key já usada em outra consulta.")
            if anterior["consulta_id"] is None:
                raise HTTPException(status_code=409, detail="Este pedido ainda está em andamento.")
            # Repetição do mesmo pedido: devolve a consulta já feita, sem cobrar de novo.
            consulta = get_consulta(anterior["consulta_id"], user["id"])
            return JSONResponse(_consulta_json(consulta), status_code=200)

    consulta_id = None
    try:
        consulta_id = executar_consulta(user, tipo, valor, pedido.renavam)
    except ConsultaRecusada as exc:
        if exc.consulta_id is not None:
            api_chaves.marcar_consulta(exc.consulta_id, chave_id)
        return JSONResponse(
            {"detail": exc.mensagem, "consulta_id": exc.consulta_id},
            status_code=STATUS_POR_MOTIVO[exc.motivo],
        )
    finally:
        if referencia and consulta_id is None:
            api_chaves.liberar_pedido(user["id"], referencia)

    api_chaves.marcar_consulta(consulta_id, chave_id)
    consulta = get_consulta(consulta_id, user["id"])
    if referencia:
        if consulta["status"] == "erro":  # recusada pelo fornecedor e já estornada
            api_chaves.liberar_pedido(user["id"], referencia)
        else:
            api_chaves.concluir_pedido(user["id"], referencia, consulta_id)
    return _consulta_json(consulta)


def _consulta_do_cliente(consulta_id: int, user: dict) -> dict:
    consulta = get_consulta(consulta_id, user["id"])
    if consulta is None:
        raise HTTPException(status_code=404, detail="Consulta não encontrada")
    if consulta["status"] == "processando":
        atualizar_uniao21(consulta_id)
        consulta = get_consulta(consulta_id, user["id"])
    return consulta


@router.get("/api/v1/consultas/{consulta_id}", tags=["API"])
def api_consulta(consulta_id: int, acesso=Depends(_autenticado)):
    user, _ = acesso
    return _consulta_json(_consulta_do_cliente(consulta_id, user))


@router.get("/api/v1/consultas/{consulta_id}/pdf", tags=["API"])
def api_consulta_pdf(consulta_id: int, acesso=Depends(_autenticado)):
    """O documento emitido, quando houver; senão, o relatório em PDF da consulta."""
    user, _ = acesso
    consulta = _consulta_do_cliente(consulta_id, user)
    if consulta["status"] != "sucesso":
        raise HTTPException(status_code=409, detail="A consulta ainda não tem PDF. Veja o campo 'status'.")
    anexo = get_anexo(consulta_id)
    if anexo is not None:
        return resposta_documento(gzip.decompress(anexo["anexo_blob"]), anexo["anexo_nome"], baixar=True)
    if not consulta["resultado_json"]:
        raise HTTPException(status_code=404, detail="Esta consulta não possui PDF")
    return Response(
        content=gerar_pdf_consulta(consulta, json.loads(consulta["resultado_json"])),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="consulta-{consulta_id}.pdf"'},
    )


def _endereco(request: Request) -> str:
    return (os.getenv("APP_BASE_URL") or str(request.base_url)).rstrip("/")


@router.get("/api/documentacao", response_class=HTMLResponse, include_in_schema=False)
def api_documentacao(request: Request):
    """Aberta de propósito: é o que o programador do despachante precisa ler. Não mostra dados."""
    user = get_current_user(request)
    return templates.TemplateResponse(
        request, "api_documentacao.html", {"user": user, "endereco": _endereco(request)}
    )


def _pagina_api(request: Request, user: dict, chave_nova=None, erro=None, status_code: int = 200):
    resposta = templates.TemplateResponse(
        request,
        "admin_api.html",
        {
            "user": get_user_by_id(user["id"]),
            "chaves": api_chaves.listar_chaves(),
            "clientes": api_chaves.clientes_aprovados(),
            "chave_nova": chave_nova,
            "erro": erro,
            "endereco": _endereco(request),
        },
        status_code=status_code,
    )
    resposta.headers["Cache-Control"] = "no-store"
    return resposta


@router.get("/admin/api", response_class=HTMLResponse, include_in_schema=False)
def admin_api_page(request: Request):
    user, redirect = _exigir_admin(request)
    if redirect:
        return redirect
    return _pagina_api(request, user)


@router.post("/admin/api/chaves", response_class=HTMLResponse, include_in_schema=False)
def admin_api_criar_chave(request: Request, user_id: int = Form(...), nome: str = Form("")):
    user, redirect = _exigir_admin(request)
    if redirect:
        return redirect
    try:
        chave = api_chaves.criar_chave(user_id, nome, user["id"])
    except api_chaves.ChaveInvalida as exc:
        return _pagina_api(request, user, erro=str(exc), status_code=400)
    return _pagina_api(request, user, chave_nova=chave)


@router.post("/admin/api/chaves/{chave_id}/revogar", include_in_schema=False)
def admin_api_revogar_chave(request: Request, chave_id: int):
    user, redirect = _exigir_admin(request)
    if redirect:
        return redirect
    api_chaves.revogar_chave(chave_id)
    return RedirectResponse(url="/admin/api", status_code=303)
