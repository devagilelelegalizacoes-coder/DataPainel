import gzip
import json
import logging

from app.templates import templates

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import fornecedores
from app.auth import get_current_user, get_user_by_id
from app.consulta_formatter import montar_view
from app.consulta_types import MAX_DOCUMENTOS_EXIGIDOS, get_consulta_type, listar_consulta_types
from app.credits import (
    SaldoInsuficienteError,
    debitar_creditos,
    estornar_creditos,
    get_anexo,
    get_consulta,
    get_documento_consulta,
    listar_consultas,
    listar_documentos_consulta,
    marcar_consulta_manual_erro,
    registrar_consulta,
    salvar_documento_consulta,
)
from app.documentos import DocumentoInvalidoError, ler_documento_sync, resposta_documento
from app.modelos_consulta import MODELOS
from app.orcamento import TIPO_ID as ORCAMENTO_TIPO_ID
from app.pdf_report import gerar_pdf_consulta
from app.pricing import resolver_custo, resolver_custos
from apibrasil.agregados_propria import AgregadosPropriaService
from apibrasil.analitico_veicular import AnaliticoVeicularService
from apibrasil.base_estadual import BaseEstadualService
from apibrasil.base_nacional import BaseNacionalService
from apibrasil.base_nacional_v2 import (
    APIBrasilConfig,
    APIBrasilError,
    BaseNacionalV2Service,
)
from app.saldo_apibrasil import sem_saldo_para
from app.saldo_uniao21 import atualizar_saldo_da_api
from app.saldo_uniao21 import sem_saldo_para as sem_saldo_uniao21
from app.orcamento_regras import normalizar_chassi, normalizar_placa, normalizar_renavam, placa_valida
from app.uniao21_emissao import SERVICOS as SERVICOS_UNIAO21
from app.uniao21_emissao import atualizar as atualizar_uniao21
from app.uniao21_emissao import atualizar_pendentes, solicitar as solicitar_uniao21
from apibrasil.apiplacas import ROTAS, ApiPlacasService, saldo_insuficiente_apiplacas
from apibrasil.csv_completa import CsvCompletaService
from apibrasil.debitos_v4 import DebitosV4Service
from apibrasil.gravame import GravameService
from apibrasil.leilao import LeilaoService
from apibrasil.veicular_agrupados import VeicularAgrupadosService
from apibrasil.veicular_relatorio import VeicularRelatorioService

router = APIRouter()
logger = logging.getLogger(__name__)


def _resumo_veiculo(resultado: dict) -> str:
    view = montar_view(resultado)
    if not view.campos_principais:
        return "Consulta concluída"
    return " · ".join(valor for _, valor in view.campos_principais[:3])


def _sem_saldo_fornecedor(tipo) -> bool:
    """Verifica, antes de cobrar o cliente, se o fornecedor da consulta tem saldo para executá-la."""
    if tipo.custo_apibrasil_centavos <= 0:
        return False
    if tipo.id in SERVICOS_UNIAO21:
        return sem_saldo_uniao21(tipo.custo_apibrasil_centavos)
    if tipo.id not in fornecedores.TIPOS_NATIVOS:
        return fornecedores.sem_saldo_fornecedor(tipo)
    if tipo.id in ROTAS:
        return saldo_insuficiente_apiplacas(tipo.custo_apibrasil_centavos)
    return sem_saldo_para(tipo.custo_apibrasil_centavos)


def _executar_consulta(tipo_id: str, valor: str) -> dict:
    if tipo_id not in fornecedores.TIPOS_NATIVOS:
        tipo = get_consulta_type(tipo_id)
        if tipo is None:
            raise APIBrasilError("Tipo de consulta ainda não implementado", status_code=501)
        return fornecedores.consultar(tipo, valor)

    config = APIBrasilConfig.from_env()

    if tipo_id == "base-nacional-v2":
        service = BaseNacionalV2Service(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "agregados-propria":
        service = AgregadosPropriaService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "nacional":
        service = BaseNacionalService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "estadual":
        service = BaseEstadualService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "gravame":
        service = GravameService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "analitico-veicular":
        service = AnaliticoVeicularService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "veicular-agrupados":
        service = VeicularAgrupadosService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "relatorio-veicular":
        service = VeicularRelatorioService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "leilao":
        service = LeilaoService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id == "csv-completa":
        service = CsvCompletaService(config)
        return service.consultar_placa(placa=valor, homolog=False)

    if tipo_id in ROTAS:
        return ApiPlacasService.from_env().consultar_placa(tipo_id, valor)

    if tipo_id == "debitos-v4":
        service = DebitosV4Service(config)
        return service.consultar_placa(placa=valor, homolog=False)

    raise APIBrasilError("Tipo de consulta ainda não implementado", status_code=501)


@router.get("/consultas", response_class=HTMLResponse)
def consultas_page(request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    consultas = listar_consultas(user["id"], limit=20)
    if any(c["status"] == "processando" for c in consultas):
        atualizar_pendentes(user["id"])
        user = get_user_by_id(user["id"])  # um pedido com erro devolve créditos
        consultas = listar_consultas(user["id"], limit=20)
    tipos = [t for t in listar_consulta_types() if t.visivel_para(user["tipo_profissional"])]
    return templates.TemplateResponse(
        request,
        "consultas.html",
        {
            "user": user,
            "consultas": consultas,
            "tipos": tipos,
            "precos": resolver_custos(user, tipos),
            "resultado": None,
            "erro": None,
            "modelos": MODELOS,
        },
    )


def _ler_documentos_exigidos(tipo, arquivos: list) -> list[tuple[str, str, str, bytes]]:
    """Lê e valida os documentos exigidos: (nome do documento, nome do arquivo, tipo, conteúdo).

    Roda antes da cobrança: documento ausente ou inválido não gera débito nem chamada à API.
    """
    documentos = []
    for nome_documento, arquivo in zip(tipo.lista_documentos_exigidos, arquivos):
        if arquivo is None or not arquivo.filename:
            raise DocumentoInvalidoError("Envie todos os documentos exigidos para esta consulta.")
        try:
            conteudo, arquivo_tipo = ler_documento_sync(arquivo)
        except DocumentoInvalidoError as exc:
            raise DocumentoInvalidoError(f"{nome_documento}: {exc} Nenhum crédito foi cobrado.") from exc
        documentos.append((nome_documento, arquivo.filename, arquivo_tipo, conteudo))
    return documentos


def _salvar_documentos_consulta(consulta_id: int, documentos: list[tuple[str, str, str, bytes]]) -> None:
    for nome_documento, arquivo_nome, arquivo_tipo, conteudo in documentos:
        salvar_documento_consulta(
            consulta_id=consulta_id,
            nome_documento=nome_documento,
            arquivo_nome=arquivo_nome,
            arquivo_tipo=arquivo_tipo,
            arquivo_blob=gzip.compress(conteudo, compresslevel=6),
            tamanho_original=len(conteudo),
        )


class ConsultaRecusada(Exception):
    """Consulta que não foi feita ou não deu certo. Nada fica cobrado.

    `motivo`: entrada, saldo, indisponivel ou fornecedor. `consulta_id` vem preenchido quando a
    falha ficou registrada no histórico.
    """

    def __init__(self, mensagem: str, motivo: str, consulta_id: int | None = None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.motivo = motivo
        self.consulta_id = consulta_id


def _pedir_uniao21(user, tipo, valor: str, renavam: str, custo: int) -> int:
    """Valida a entrada, envia o pedido à União 21 e devolve o id da consulta."""
    servico = SERVICOS_UNIAO21[tipo.id]
    if servico.parametro == "chassi":
        valor = normalizar_chassi(valor)
        if not valor:
            raise ConsultaRecusada("Chassi inválido: precisa ter 17 caracteres. Nenhum crédito foi cobrado.", "entrada")
    else:
        valor = normalizar_placa(valor)
        if not placa_valida(valor):
            raise ConsultaRecusada("Placa inválida. Nenhum crédito foi cobrado.", "entrada")
    renavam_n = None
    if servico.pede_renavam:
        if not any(c.isdigit() for c in renavam):
            raise ConsultaRecusada("Informe o Renavam. Nenhum crédito foi cobrado.", "entrada")
        renavam_n = normalizar_renavam(renavam)
    try:
        consulta_id = solicitar_uniao21(user["id"], tipo.id, valor, renavam_n, custo)
    except SaldoInsuficienteError as exc:
        raise ConsultaRecusada(str(exc), "saldo") from exc
    except (APIBrasilError, RuntimeError) as exc:
        logger.warning("União 21 indisponível: %s", exc)
        raise ConsultaRecusada(
            "Este serviço está temporariamente indisponível. Nenhum crédito foi cobrado.", "indisponivel"
        ) from exc
    try:
        atualizar_saldo_da_api()
    except Exception:
        logger.warning("Saldo da União 21 não atualizado", exc_info=True)
    return consulta_id


def executar_consulta(user: dict, tipo, valor: str, renavam: str = "", arquivos: list | None = None) -> int:
    """Debita, consulta o fornecedor e registra o resultado (ou estorna), tudo na mesma thread.

    Usado pelo site e pela API: as regras de cobrança ficam só aqui. Devolve o id da consulta ou
    levanta ConsultaRecusada. Quem chama confere antes se o usuário pode ver este tipo.
    """
    valor = valor.strip().upper()
    custo = resolver_custo(user, tipo)
    pelo_painel = not tipo.manual and tipo.id not in fornecedores.TIPOS_NATIVOS

    if not tipo.disponivel:
        raise ConsultaRecusada(f"A consulta '{tipo.nome}' ainda não está disponível.", "indisponivel")
    if pelo_painel and fornecedores.pendencia(tipo):
        raise ConsultaRecusada(
            "Esta consulta está temporariamente indisponível. Nenhum crédito foi cobrado.", "indisponivel"
        )
    try:
        if pelo_painel:
            valor = fornecedores.normalizar_valor(tipo, valor)
        documentos = _ler_documentos_exigidos(tipo, arquivos or [None] * MAX_DOCUMENTOS_EXIGIDOS)
    except DocumentoInvalidoError as exc:
        raise ConsultaRecusada(str(exc), "entrada") from exc
    except fornecedores.ConfiguracaoInvalida as exc:
        raise ConsultaRecusada(f"{exc} Nenhum crédito foi cobrado.", "entrada") from exc

    if _sem_saldo_fornecedor(tipo):
        # Checado antes de cobrar: o cliente não paga por uma consulta que a APIBrasil não vai executar.
        raise ConsultaRecusada(
            "Esta consulta está temporariamente indisponível. Nenhum crédito foi cobrado. Tente novamente mais tarde.",
            "indisponivel",
        )
    if tipo.id in SERVICOS_UNIAO21:
        return _pedir_uniao21(user, tipo, valor, renavam, custo)

    try:
        debitar_creditos(user["id"], custo)
    except SaldoInsuficienteError as exc:
        raise ConsultaRecusada(str(exc), "saldo") from exc

    if tipo.manual:
        # Se gravar o pedido ou os documentos falhar depois do débito, o crédito é devolvido.
        consulta_id = None
        try:
            consulta_id = registrar_consulta(
                user_id=user["id"],
                tipo=tipo.id,
                placa=valor,
                custo_creditos=custo,
                status="pendente",
                resultado_resumo="Aguardando atendimento de um operador",
            )
            _salvar_documentos_consulta(consulta_id, documentos)
        except Exception as exc:
            logger.exception("Falha ao registrar consulta manual %s", tipo.id)
            estornar_creditos(user["id"], custo)
            if consulta_id is not None:
                marcar_consulta_manual_erro(consulta_id, "Falha ao registrar o pedido")
            raise ConsultaRecusada(
                "Não foi possível registrar o pedido. Créditos estornados.", "indisponivel"
            ) from exc
        return consulta_id

    # Tudo que pode falhar antes de a consulta estar pronta fica dentro deste try.
    # Qualquer exceção devolve o crédito; antes só APIBrasilError fazia isso.
    try:
        resultado = _executar_consulta(tipo.id, valor)
        resumo = _resumo_veiculo(resultado)
        resultado_json = json.dumps(resultado, ensure_ascii=False)
    except Exception as exc:
        if isinstance(exc, APIBrasilError):
            mensagem = exc.message
        else:
            logger.exception("Falha inesperada na consulta %s", tipo.id)
            mensagem = "falha inesperada ao consultar. Tente novamente em instantes"
        estornar_creditos(user["id"], custo)
        consulta_id = registrar_consulta(
            user_id=user["id"],
            tipo=tipo.id,
            placa=valor,
            custo_creditos=0,
            status="erro",
            erro_mensagem=mensagem,
        )
        raise ConsultaRecusada(
            f"Erro na consulta: {mensagem} (créditos estornados)", "fornecedor", consulta_id
        ) from exc

    consulta_id = registrar_consulta(
        user_id=user["id"],
        tipo=tipo.id,
        placa=valor,
        custo_creditos=custo,
        status="sucesso",
        resultado_resumo=resumo,
        resultado_json=resultado_json,
        custo_apibrasil_centavos=tipo.custo_apibrasil_centavos,
    )
    _salvar_documentos_consulta(consulta_id, documentos)
    return consulta_id


@router.post("/consultas/{tipo_id}", response_class=HTMLResponse)
async def consultas_submit(
    request: Request,
    tipo_id: str,
    placa: str = Form(...),
    documento_1: UploadFile | None = File(None),
    documento_2: UploadFile | None = File(None),
    documento_3: UploadFile | None = File(None),
    documento_4: UploadFile | None = File(None),
    documento_5: UploadFile | None = File(None),
    renavam: str = Form(""),
):
    # O fornecedor pode levar dezenas de segundos para responder. Fora de uma thread, essa espera
    # trava o servidor inteiro e nenhuma outra página abre.
    arquivos = [documento_1, documento_2, documento_3, documento_4, documento_5][:MAX_DOCUMENTOS_EXIGIDOS]
    return await run_in_threadpool(_processar_consulta, request, tipo_id, placa, arquivos, renavam)


def _processar_consulta(request: Request, tipo_id: str, placa: str, arquivos: list, renavam: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    if tipo_id == ORCAMENTO_TIPO_ID:
        # Tem fluxo e cobrança próprios em /orcamento.
        return RedirectResponse(url="/orcamento", status_code=303)

    tipo = get_consulta_type(tipo_id)
    if tipo is None:
        raise HTTPException(status_code=404, detail="Tipo de consulta não encontrado")
    if tipo.disponivel and not tipo.visivel_para(user["tipo_profissional"]):
        raise HTTPException(status_code=403, detail="Esta consulta não está disponível para o seu segmento")

    try:
        consulta_id = executar_consulta(user, tipo, placa, renavam, arquivos)
    except ConsultaRecusada as exc:
        erro = exc.mensagem
    else:
        return RedirectResponse(url=f"/consultas/historico/{consulta_id}", status_code=303)

    user = get_user_by_id(user["id"])
    consultas = listar_consultas(user["id"], limit=20)
    tipos = [t for t in listar_consulta_types() if t.visivel_para(user["tipo_profissional"])]

    return templates.TemplateResponse(
        request,
        "consultas.html",
        {
            "user": user,
            "consultas": consultas,
            "tipos": tipos,
            "precos": resolver_custos(user, tipos),
            "tipo_ativo": tipo,
            "erro": erro,
            "modelos": MODELOS,
        },
    )


@router.get("/consultas/modelo/{tipo_id}", response_class=HTMLResponse)
def consulta_modelo(request: Request, tipo_id: str):
    """Exemplo com dados fictícios. Não cobra, não chama fornecedor e não grava nada."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    tipo = get_consulta_type(tipo_id)
    modelo = MODELOS.get(tipo_id)
    if tipo is None or modelo is None or not tipo.visivel_para(user["tipo_profissional"]):
        raise HTTPException(status_code=404, detail="Modelo não encontrado")

    view = montar_view(modelo.resultado)
    return templates.TemplateResponse(
        request,
        "consulta_modelo.html",
        {
            "user": user,
            "tipo": tipo,
            "custo": resolver_custo(user, tipo),
            "observacao": modelo.observacao,
            "campos_principais": view.campos_principais,
            "secoes": view.secoes,
        },
    )


@router.get("/consultas/historico/{consulta_id}", response_class=HTMLResponse)
def consulta_detalhe(request: Request, consulta_id: int):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    consulta = get_consulta(consulta_id, user["id"])
    if consulta is None:
        raise HTTPException(status_code=404, detail="Consulta não encontrada")
    if consulta["status"] == "processando":
        atualizar_uniao21(consulta_id)
        consulta = get_consulta(consulta_id, user["id"])
        user = get_user_by_id(user["id"])

    resultado = json.loads(consulta["resultado_json"]) if consulta["resultado_json"] else None
    if consulta["status"] == "processando":
        resultado = None  # controle interno do pedido
    view = montar_view(resultado)
    tipo = get_consulta_type(consulta["tipo"])
    documentos = listar_documentos_consulta(consulta_id)

    return templates.TemplateResponse(
        request,
        "consulta_detalhe.html",
        {
            "user": user,
            "consulta": consulta,
            "tipo": tipo,
            "campos_principais": view.campos_principais,
            "secoes": view.secoes,
            "json_tecnico": view.json_tecnico,
            "documentos": documentos,
        },
    )


@router.get("/consultas/historico/{consulta_id}/pdf")
def consulta_pdf(request: Request, consulta_id: int):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    consulta = get_consulta(consulta_id, user["id"])
    if consulta is None:
        raise HTTPException(status_code=404, detail="Consulta não encontrada")
    if not consulta["resultado_json"]:
        raise HTTPException(status_code=400, detail="Esta consulta não possui dados para gerar PDF")

    resultado = json.loads(consulta["resultado_json"])
    pdf_bytes = gerar_pdf_consulta(consulta, resultado)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="consulta-{consulta["placa"]}-{consulta["id"]}.pdf"'
        },
    )


@router.get("/consultas/historico/{consulta_id}/anexo")
def consulta_anexo(request: Request, consulta_id: int):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    consulta = get_consulta(consulta_id, user["id"])
    if consulta is None:
        raise HTTPException(status_code=404, detail="Consulta não encontrada")

    anexo = get_anexo(consulta_id)
    if anexo is None:
        raise HTTPException(status_code=404, detail="Esta consulta não possui anexo")

    conteudo = gzip.decompress(anexo["anexo_blob"])
    return resposta_documento(conteudo, anexo["anexo_nome"], baixar=True)


@router.get("/consultas/historico/{consulta_id}/documentos/{doc_id}")
def consulta_documento_download(request: Request, consulta_id: int, doc_id: int):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    consulta = get_consulta(consulta_id, user["id"])
    if consulta is None:
        raise HTTPException(status_code=404, detail="Consulta não encontrada")

    documento = get_documento_consulta(doc_id)
    if documento is None or documento["consulta_id"] != consulta_id:
        raise HTTPException(status_code=404, detail="Documento não encontrado")

    conteudo = gzip.decompress(documento["arquivo_blob"])
    return resposta_documento(conteudo, documento["arquivo_nome"])
