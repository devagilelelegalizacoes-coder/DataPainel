from urllib.parse import quote_plus

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import get_current_user, get_user_by_id
from app.consulta_types import ConsultaType, get_consulta_type
from app.credits import SaldoInsuficienteError
from app.orcamento import (
    STATUS_BADGE,
    STATUS_ROTULO,
    TIPO_ID,
    buscar,
    criar,
    iniciar,
    listar,
    placa_nova,
    reiniciar,
)
from app.orcamento_regras import (
    ROTULOS_ETAPAS,
    ETAPAS,
    formatar_brl,
    mascarar_documento,
    normalizar_chassi,
    normalizar_documento,
    normalizar_placa,
    normalizar_renavam,
    placa_valida,
)
from app.pricing import resolver_custo
from app.templates import templates

router = APIRouter()

INDISPONIVEL = "O orçamento veicular está indisponível no momento. Nenhum crédito foi cobrado."


def _erro_redirect(url: str, mensagem: str) -> RedirectResponse:
    return RedirectResponse(url=f"{url}?erro={quote_plus(mensagem)}", status_code=303)


def _digitos(texto: str) -> str:
    return "".join(c for c in (texto or "") if c.isdigit())


def _pode_ver(user: dict, orc: dict) -> bool:
    return bool(user["is_admin"]) or orc["user_id"] == user["id"]


def _tipo_liberado(user: dict) -> ConsultaType | None:
    """Card do orçamento, se estiver ativo e visível para o segmento deste usuário."""
    tipo = get_consulta_type(TIPO_ID)
    if tipo is None or not tipo.disponivel or not tipo.visivel_para(user["tipo_profissional"]):
        return None
    return tipo


@router.get("/orcamento", response_class=HTMLResponse)
def orcamento_pagina(request: Request, erro: str | None = None):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    historico = listar(None if user["is_admin"] else user["id"])
    for item in historico:
        item["status_rotulo"] = STATUS_ROTULO.get(item["status"], item["status"])
        item["status_badge"] = STATUS_BADGE.get(item["status"], "")
        item["total_formatado"] = formatar_brl(item["total_centavos"]) if item["total_centavos"] is not None else "—"

    tipo = _tipo_liberado(user)
    return templates.TemplateResponse(
        request,
        "orcamento.html",
        {
            "user": user,
            "historico": historico,
            "erro": erro,
            "tipo": tipo,
            "custo": resolver_custo(user, tipo) if tipo else None,
        },
    )


@router.post("/orcamento")
def orcamento_criar(
    request: Request,
    placa: str = Form(...),
    renavam: str = Form(""),
    chassi: str = Form(""),
    documento: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    tipo = _tipo_liberado(user)
    if tipo is None:
        return _erro_redirect("/orcamento", INDISPONIVEL)

    placa_n = normalizar_placa(placa)
    if not placa_valida(placa_n):
        return _erro_redirect("/orcamento", "Placa inválida. Use 3 letras e 4 caracteres, ex.: ABC1D23.")

    renavam_n = normalizar_renavam(renavam) if renavam.strip() else None
    if renavam.strip() and not _digitos(renavam):
        return _erro_redirect("/orcamento", "O Renavam deve conter apenas números.")

    chassi_n = normalizar_chassi(chassi) if chassi.strip() else None
    if chassi.strip() and not chassi_n:
        return _erro_redirect("/orcamento", "Chassi inválido: precisa ter 17 caracteres (sem asteriscos).")

    documento_n = None
    if documento.strip():
        documento_n = normalizar_documento(documento)
        if not documento_n:
            return _erro_redirect("/orcamento", "CPF ou CNPJ inválido.")

    try:
        orc_id, novo = criar(
            user["id"], placa_n, renavam_n, chassi_n, documento_n,
            custo_creditos=resolver_custo(user, tipo),
            custo_fornecedor_centavos=tipo.custo_apibrasil_centavos,
        )
    except SaldoInsuficienteError as exc:
        return _erro_redirect("/orcamento", str(exc))
    if novo:
        iniciar(orc_id)
    return RedirectResponse(url=f"/orcamento/{orc_id}", status_code=303)


@router.get("/orcamento/{orc_id}", response_class=HTMLResponse)
def orcamento_detalhe(request: Request, orc_id: int, erro: str | None = None):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    orc = buscar(orc_id)
    if not orc or not _pode_ver(user, orc):
        raise HTTPException(status_code=404, detail="Consulta não encontrada")

    etapas_lista = []
    for chave, rotulo in ETAPAS:
        estado = orc["etapas"].get(chave, {"status": "aguardando", "motivo": None})
        etapas_lista.append({"chave": chave, "rotulo": rotulo, "status": estado["status"], "motivo": estado.get("motivo")})

    custo_continuar = None
    if orc["status"] == "aguardando_renavam":
        dono = get_user_by_id(orc["user_id"])
        tipo = _tipo_liberado(dono)
        if tipo:
            custo_continuar = resolver_custo(dono, tipo) if placa_nova(orc["placa"]) else 0

    dados = orc["resultado"]
    return templates.TemplateResponse(
        request,
        "orcamento_detalhe.html",
        {
            "user": user,
            "orc": orc,
            "erro": erro,
            "custo_continuar": custo_continuar,
            "status_rotulo": STATUS_ROTULO.get(orc["status"], orc["status"]),
            "status_badge": STATUS_BADGE.get(orc["status"], ""),
            "executando": orc["status"] == "executando",
            "etapas": etapas_lista,
            "dados": dados,
            "resumo": dados.get("resumo") or {},
            "veiculo": dados.get("veiculo") or {},
            "documento_mascarado": mascarar_documento(dados.get("documento")),
            "brl": formatar_brl,
            "rotulos_etapas": ROTULOS_ETAPAS,
        },
    )


@router.post("/orcamento/{orc_id}/continuar")
def orcamento_continuar(
    request: Request,
    orc_id: int,
    renavam: str = Form(...),
    chassi: str = Form(""),
    documento: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    orc = buscar(orc_id)
    if not orc or not _pode_ver(user, orc):
        raise HTTPException(status_code=404, detail="Consulta não encontrada")

    url = f"/orcamento/{orc_id}"
    if not _digitos(renavam):
        return _erro_redirect(url, "Informe o Renavam (apenas números).")
    renavam_n = normalizar_renavam(renavam)

    chassi_n = normalizar_chassi(chassi) if chassi.strip() else None
    if chassi.strip() and not chassi_n:
        return _erro_redirect(url, "Chassi inválido: precisa ter 17 caracteres (sem asteriscos).")

    documento_n = None
    if documento.strip():
        documento_n = normalizar_documento(documento)
        if not documento_n:
            return _erro_redirect(url, "CPF ou CNPJ inválido.")

    # Quem paga é sempre o dono do orçamento, mesmo quando o admin continua por ele.
    dono = get_user_by_id(orc["user_id"])
    tipo = _tipo_liberado(dono)
    if tipo is None:
        return _erro_redirect(url, INDISPONIVEL)
    try:
        retomado = reiniciar(
            orc_id, dono["id"], renavam_n, chassi_n, documento_n,
            custo_creditos=resolver_custo(dono, tipo),
            custo_fornecedor_centavos=tipo.custo_apibrasil_centavos,
        )
    except SaldoInsuficienteError as exc:
        return _erro_redirect(url, str(exc))
    if not retomado:
        return _erro_redirect(url, "Esta consulta não pode ser retomada.")
    iniciar(orc_id)
    return RedirectResponse(url=url, status_code=303)
