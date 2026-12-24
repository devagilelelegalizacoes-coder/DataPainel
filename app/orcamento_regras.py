"""Regras do orçamento veicular: pipeline de 8 etapas, totais e situação.

Este módulo não acessa banco nem HTTP. Recebe:
  - `api`: objeto com os métodos de apibrasil.consulta_facil.ConsultaFacilClient;
  - `cache`: objeto com get(placa) e set(placa, renavam, chassi, dados) para a identificação paga;
  - `buscar_renavam` (opcional): consulta o Renavam pela placa em outra fonte, quando a API não o traz.
    Devolve (renavam, motivo da falha).
  - `progresso`: função chamada a cada mudança de etapa, com (etapas, dados).
Assim os cenários da especificação são testados com respostas simuladas, sem chamar a API paga.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Optional

from apibrasil.consulta_facil import ConsultaFacilError
from app.saldo_apibrasil import parse_valor_brl

PLACA_RE = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$")
CHASSI_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
TERMOS_TRANSITADA = ("TRANSITAD", "PGTO OBRIGAT", "PAGAMENTO OBRIGAT")

# (chave, rótulo) das 8 etapas, na ordem de execução.
ETAPAS = [
    ("identificacao", "Identificação do veículo"),
    ("sefaz_cpf", "Proprietário (SEFAZ)"),
    ("detran_cadastro", "Cadastro DETRAN"),
    ("nada_consta", "Nada consta e apreensão (DETRAN)"),
    ("ipva", "IPVA (SEFAZ)"),
    ("multas_detran", "Multas (DETRAN)"),
    ("grm", "GRM - multas (Bradesco)"),
    ("grt", "GRT - taxas (Bradesco)"),
]
ROTULOS_ETAPAS = dict(ETAPAS)

FLAGS_NADA_CONSTA = [
    ("MULTAS", "Multas"),
    ("IPVA", "IPVA"),
    ("DIVIDA_ATIVA", "Dívida ativa"),
    ("TAXA_DE_LICENCIAMENTO_ANUAL", "Taxa de licenciamento anual"),
    ("TAXA_DE_EMISSAO_DE_CRLV", "Taxa de emissão do CRLV"),
    ("LICENCIAMENTO_ATRASADO", "Licenciamento atrasado"),
    ("DPVAT", "DPVAT"),
]
FLAGS_GRT = ("TAXA_DE_LICENCIAMENTO_ANUAL", "TAXA_DE_EMISSAO_DE_CRLV", "LICENCIAMENTO_ATRASADO")


# ---------- utilidades ----------

def norm(texto: Any) -> str:
    """Maiúsculas, sem acentos e sem espaços nas pontas. Usada para comparar textos e chaves."""
    if texto is None:
        return ""
    s = unicodedata.normalize("NFKD", str(texto))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()


def _pegar(obj: Any, nome: str) -> Any:
    """Lê uma chave de dict ignorando maiúsculas e acentos (a API usa nomes com acento em alguns campos)."""
    if not isinstance(obj, dict):
        return None
    alvo = norm(nome)
    for chave, valor in obj.items():
        if norm(chave) == alvo:
            return valor
    return None


def _caminho(obj: Any, *chaves: str) -> Any:
    atual = obj
    for chave in chaves:
        atual = _pegar(atual, chave)
        if atual is None:
            return None
    return atual


def normalizar_placa(placa: Any) -> str:
    return re.sub(r"[\s\-]", "", str(placa or "")).upper()


def placa_valida(placa: str) -> bool:
    return bool(PLACA_RE.match(placa))


def normalizar_renavam(renavam: Any) -> Optional[str]:
    digitos = re.sub(r"\D", "", str(renavam or ""))
    if not digitos:
        return None
    return digitos.zfill(11)


def normalizar_chassi(chassi: Any) -> Optional[str]:
    """Devolve o chassi em maiúsculas se for válido (17 caracteres); caso contrário None."""
    texto = re.sub(r"\s", "", str(chassi or "")).upper()
    return texto if CHASSI_RE.match(texto) else None


def normalizar_documento(documento: Any) -> Optional[str]:
    digitos = re.sub(r"\D", "", str(documento or ""))
    return digitos if len(digitos) in (11, 14) else None


def tipo_documento(documento: str) -> str:
    return "CPF" if len(documento) == 11 else "CNPJ"


def mascarar_documento(documento: Optional[str]) -> Optional[str]:
    if not documento:
        return None
    if len(documento) == 11:
        return f"***.***.***-{documento[-2:]}"
    return f"**.***.***/****-{documento[-2:]}"


def formatar_brl(centavos: Optional[int]) -> str:
    """Formato brasileiro: R$ 1.234,56."""
    if centavos is None:
        return "—"
    texto = f"{centavos / 100:,.2f}"
    return "R$ " + texto.translate(str.maketrans(",.", ".,"))


def _sim_nao(valor: Any) -> Optional[str]:
    if valor is None:
        return None
    return norm(valor)


def _sim(valor: Any) -> bool:
    if isinstance(valor, bool):
        return valor
    return norm(valor) in ("SIM", "TRUE", "1")


def _lista(valor: Any) -> list:
    return valor if isinstance(valor, list) else []


# ---------- interpretação de cada etapa ----------

def interpretar_cadastro(data: dict) -> dict:
    combustivel = norm(data.get("combustivel"))
    observacoes = str(data.get("observacoes") or "")
    obs = norm(observacoes)

    gnv = "GNV" in combustivel or "GAS NATURAL" in combustivel

    if not _sim(data.get("has_gravame")):
        gravame = "nenhum"
    elif "BAIXA" in obs and "PENDENTE" in obs:
        gravame = "baixa_pendente"
    elif "INCLUSAO" in obs and "PENDENTE" in obs:
        gravame = "inclusao_pendente"
    else:
        gravame = "ativo"

    comunicacao = None
    if _sim(data.get("comunicacao_venda")):
        comunicacao = "intencao_venda" if "INTENCAO" in obs else "comunicacao_venda"

    return {
        "nome": data.get("nome"),
        "licenciamento": data.get("licenciamento"),
        "combustivel": data.get("combustivel"),
        "observacoes": observacoes,
        "mensagem_detran": data.get("mensagem_detran"),
        "gnv": gnv,
        "gravame": gravame,
        "comunicacao": comunicacao,
    }


def _multa_aberta(item: Any) -> Optional[dict]:
    """Converte um item da lista do DETRAN; None se estiver paga ou for inválido."""
    if not isinstance(item, dict):
        return None
    if norm(_pegar(item, "status_de_pagamento")) == "PAGO":
        return None
    tipo = norm(_pegar(item, "tipo_status"))
    transitada = any(termo in tipo for termo in TERMOS_TRANSITADA)
    return {
        "auto": str(_pegar(item, "auto_de_infrao") or "").strip(),
        "tipo_status": _pegar(item, "tipo_status"),
        "status_pagamento": _pegar(item, "status_de_pagamento"),
        "valor_original_centavos": parse_valor_brl(_pegar(item, "valor_original")) or 0,
        "data_infracao": _pegar(item, "data_da_infrao"),
        "descricao": _pegar(item, "descrio"),
        "orgao": _pegar(item, "rgo_emissor"),
        "transitada": transitada,
    }


# ---------- pipeline ----------

def executar(
    placa: str,
    renavam_informado: Optional[str],
    chassi_informado: Optional[str],
    documento_informado: Optional[str],
    api: Any,
    cache: Any,
    progresso: Callable[[dict, dict], None],
    buscar_renavam: Optional[Callable[[str], tuple]] = None,
) -> dict:
    etapas = {chave: {"status": "aguardando", "motivo": None} for chave, _ in ETAPAS}
    dados: dict = {
        "placa": placa,
        "renavam": None,
        "chassi": None,
        "documento": None,
        "documento_origem": None,
        "veiculo": {},
        "proprietario": {"nome_sefaz": None, "nome_detran": None, "divergente": False},
        "detran": {},
        "nada_consta": {},
        "ipva": {"total_centavos": 0, "itens": []},
        "multas": [],
        "grm": {"por_auto": {}, "itens": []},
        "grt": {"total_centavos": 0, "itens": []},
        "resumo": {},
        "alertas": [],
        "nada_consta_itens": [],
    }

    def marcar(chave: str, status: str, motivo: Optional[str] = None) -> None:
        etapas[chave] = {"status": status, "motivo": motivo}
        progresso(etapas, dados)

    def rodar(chave: str, fn: Callable[[], tuple]) -> tuple:
        marcar(chave, "consultando")
        try:
            resultado, motivo = fn()
        except ConsultaFacilError as exc:
            marcar(chave, "falha", str(exc))
            return None, False
        marcar(chave, "ok", motivo)
        return resultado, True

    def flag(nome: str) -> Optional[str]:
        return dados["nada_consta"].get(nome)

    # 1. Identificação (paga na primeira vez; depois reaproveitada por placa)
    marcar("identificacao", "consultando")
    motivo_id: list[str] = []
    veiculo: dict = {}
    renavam: Optional[str] = None
    chassi_fonte: Any = None
    em_cache: Optional[dict] = None
    try:
        em_cache = cache.get(placa)
        if em_cache and em_cache.get("renavam"):
            renavam = em_cache["renavam"]
            chassi_fonte = em_cache.get("chassi")
            veiculo = em_cache.get("dados") or {}
            motivo_id.append("dados reutilizados (sem nova cobrança)")
        elif renavam_informado:
            data = api.placa(placa) or {}
            renavam = normalizar_renavam(renavam_informado)
            chassi_fonte = _caminho(data, "extra", "chassi")
            veiculo = {"marca_modelo": _pegar(data, "marcaModelo"), "uf": _pegar(data, "uf")}
        else:
            data = api.completa(placa) or {}
            renavam = normalizar_renavam(_caminho(data, "renavam", "dados", "renavam"))
            chassi_fonte = _caminho(data, "chassi", "dados", "chassi")
            basico = _caminho(data, "basico", "dados") or {}
            veiculo = {
                "marca_modelo": _pegar(basico, "marcamodelo"),
                "ano": _pegar(basico, "ano"),
                "ano_modelo": _pegar(basico, "anoModelo"),
                "cor": _pegar(basico, "cor"),
                "municipio": _pegar(basico, "municipio"),
                "uf": _pegar(basico, "uf"),
                "combustivel": _pegar(basico, "combustivel"),
            }
    except ConsultaFacilError as exc:
        marcar("identificacao", "falha", str(exc))
        # Se o usuário já informou o Renavam, o pipeline segue com ele; senão, para e pede o Renavam.
        renavam = normalizar_renavam(renavam_informado)
        chassi_fonte = None

    motivo_extra = None
    if not renavam and buscar_renavam:
        encontrado, motivo_extra = buscar_renavam(placa)
        renavam = normalizar_renavam(encontrado)
        if renavam:
            motivo_id.append("Renavam obtido na API Placas")
    if renavam and not renavam_informado and not (em_cache and em_cache.get("renavam")):
        cache.set(placa, renavam, normalizar_chassi(chassi_fonte), veiculo)

    chassi = normalizar_chassi(chassi_fonte) or normalizar_chassi(chassi_informado)
    dados["veiculo"] = veiculo
    dados["renavam"] = renavam
    dados["chassi"] = chassi

    if not renavam:
        # Se a API já falhou, a mensagem dela fica; senão, pedimos o Renavam ao usuário.
        if etapas["identificacao"]["status"] != "falha":
            detalhe = f" API Placas: {motivo_extra}." if motivo_extra else ""
            marcar("identificacao", "falha", f"Renavam não encontrado.{detalhe} Informe o Renavam para continuar.")
        return _resultado(etapas, dados, aguardando_renavam=True)

    if not chassi:
        motivo_id.append("chassi não disponível ou mascarado")
    marcar("identificacao", "ok", "; ".join(motivo_id) or None)

    # 2. Proprietário (SEFAZ). O CPF/CNPJ encontrado passa a ser usado nas próximas consultas.
    documento = normalizar_documento(documento_informado)
    dados["documento_origem"] = "informado" if documento else None

    def f_cpf() -> tuple:
        data = api.descobrir_cpf(renavam) or {}
        return data, None

    data_cpf, ok = rodar("sefaz_cpf", f_cpf)
    if ok:
        doc_sefaz = normalizar_documento(_pegar(data_cpf, "cpf"))
        dados["proprietario"]["nome_sefaz"] = _pegar(data_cpf, "nome")
        if doc_sefaz:
            documento = doc_sefaz
            dados["documento_origem"] = "SEFAZ"
    dados["documento"] = documento

    # 3. Cadastro DETRAN
    def f_cadastro() -> tuple:
        data = api.cadastro(placa) or {}
        return interpretar_cadastro(data), None

    detran, ok = rodar("detran_cadastro", f_cadastro)
    if ok:
        dados["detran"] = detran
        dados["proprietario"]["nome_detran"] = detran.get("nome")
        nome_sefaz = norm(dados["proprietario"]["nome_sefaz"])
        nome_detran = norm(detran.get("nome"))
        dados["proprietario"]["divergente"] = bool(nome_sefaz and nome_detran and nome_sefaz != nome_detran)

    # 4. Nada consta e apreensão (exige chassi completo e documento)
    if not chassi:
        marcar("nada_consta", "pulada", "chassi ausente ou mascarado")
    elif not documento:
        marcar("nada_consta", "pulada", "documento (CPF/CNPJ) ausente")
    else:
        def f_nada_consta() -> tuple:
            data = api.nada_consta(placa, chassi, renavam, tipo_documento(documento), documento) or {}
            debitos = _pegar(data, "debitos")
            flags = {}
            if isinstance(debitos, dict):
                flags = {norm(k): _sim_nao(v) for k, v in debitos.items()}
            if not flags:
                return {}, "DETRAN sem dados de débitos: tratado como sem nada consta"
            return flags, None

        flags, ok = rodar("nada_consta", f_nada_consta)
        dados["nada_consta"] = flags if ok and flags else {}

    # 5. IPVA: pula somente se a flag IPVA for NÃO
    if flag("IPVA") == "NAO":
        marcar("ipva", "pulada", "flag IPVA = NÃO no DETRAN")
    else:
        def f_ipva() -> tuple:
            data = api.ipva(renavam) or {}
            return data, None

        data_ipva, ok = rodar("ipva", f_ipva)
        if ok:
            dados["ipva"] = {
                "total_centavos": parse_valor_brl(_pegar(data_ipva, "total_a_pagar")) or 0,
                "itens": _lista(_pegar(data_ipva, "debitos_ipva")),
            }

    # 6. Multas DETRAN (sempre que houver documento)
    if not documento:
        marcar("multas_detran", "pulada", "documento (CPF/CNPJ) ausente")
    else:
        def f_multas() -> tuple:
            return api.multas_detran(renavam, documento), None

        bruto, ok = rodar("multas_detran", f_multas)
        if ok:
            lista = bruto if isinstance(bruto, list) else _lista(_pegar(bruto, "multas"))
            abertas = [m for m in (_multa_aberta(i) for i in lista) if m]
            dados["multas"] = abertas

    detran_respondeu = etapas["multas_detran"]["status"] == "ok"
    detran_fora = etapas["multas_detran"]["status"] == "falha"
    abertas = dados["multas"] if detran_respondeu else []

    # 7. GRM (Bradesco). Consulta só se houver multa em aberto, ou se o DETRAN não respondeu e a flag MULTAS não for NÃO.
    if not documento:
        marcar("grm", "pulada", "documento (CPF/CNPJ) ausente")
    elif not (abertas or (detran_fora and flag("MULTAS") != "NAO")):
        marcar("grm", "pulada", "sem multa em aberto no DETRAN")
    else:
        def f_grm() -> tuple:
            data = api.grm(renavam, documento) or {}
            por_auto: dict = {}
            itens = []
            for det in _lista(_pegar(data, "detalhes")):
                auto = str(_pegar(det, "auto_infracao") or "").strip()
                valor = parse_valor_brl(_pegar(det, "valor")) or 0
                por_auto[auto] = valor
                itens.append({"auto": auto, "valor_centavos": valor})
            return {"por_auto": por_auto, "itens": itens}, None

        grm, ok = rodar("grm", f_grm)
        if ok:
            dados["grm"] = grm

    # 8. GRT (Bradesco). Pula só se as três flags de taxa forem NÃO.
    if not documento:
        marcar("grt", "pulada", "documento (CPF/CNPJ) ausente")
    elif all(flag(f) == "NAO" for f in FLAGS_GRT):
        marcar("grt", "pulada", "taxas sem pendência (flags NÃO)")
    else:
        def f_grt() -> tuple:
            data = api.grt(renavam, documento) or {}
            itens = []
            total = 0
            for det in _lista(_pegar(data, "detalhes")):
                valor = parse_valor_brl(_pegar(det, "valor")) or 0
                total += valor
                itens.append({"exercicio": _pegar(det, "exercicio"), "valor_centavos": valor})
            return {"total_centavos": total, "itens": itens}, None

        grt, ok = rodar("grt", f_grt)
        if ok:
            dados["grt"] = grt

    return _resultado(etapas, dados, aguardando_renavam=False)


def _resultado(etapas: dict, dados: dict, aguardando_renavam: bool) -> dict:
    """Calcula totais, pendências, alertas e a situação final a partir das etapas."""
    if aguardando_renavam:
        dados["resumo"] = {"situacao": "aguardando_renavam", "pendencias": ["Renavam não encontrado"]}
        return {"etapas": etapas, "dados": dados, "aguardando_renavam": True}

    detran_respondeu = etapas["multas_detran"]["status"] == "ok"
    detran_fora = etapas["multas_detran"]["status"] == "falha"
    abertas = dados["multas"] if detran_respondeu else []
    por_auto = dados["grm"]["por_auto"]

    transitadas = []
    nao_transitadas = []
    for m in abertas:
        valor_grm = por_auto.get(m["auto"])
        if m["transitada"]:
            if valor_grm is not None:
                valor, origem = valor_grm, "GRM"
            else:
                valor, origem = m["valor_original_centavos"], "valor original, sem juros"
            transitadas.append({**m, "valor_centavos": valor, "origem_valor": origem})
        else:
            valor = valor_grm if valor_grm is not None else m["valor_original_centavos"]
            origem = "GRM" if valor_grm is not None else "valor original"
            nao_transitadas.append({**m, "valor_centavos": valor, "origem_valor": origem})

    autos_detran = {m["auto"] for m in abertas}
    somente_bradesco = [
        {"auto": auto, "valor_centavos": valor}
        for auto, valor in por_auto.items()
        if auto not in autos_detran
    ]

    total_transitadas = sum(m["valor_centavos"] for m in transitadas)
    ipva_c = dados["ipva"]["total_centavos"]
    grt_c = dados["grt"]["total_centavos"]
    total = ipva_c + grt_c + total_transitadas

    # Situação: PARCIAL se alguma fonte necessária falhou, ou houver ponto em aberto.
    pendencias = []
    if etapas["detran_cadastro"]["status"] == "falha":
        pendencias.append("Cadastro DETRAN não consultado")
    if etapas["nada_consta"]["status"] == "falha":
        pendencias.append("Nada consta do DETRAN não consultado")
    if etapas["ipva"]["status"] == "falha":
        pendencias.append("IPVA não consultado")
    if etapas["multas_detran"]["status"] == "falha":
        pendencias.append("Multas do DETRAN não consultadas")
    if etapas["grt"]["status"] == "falha":
        pendencias.append("GRT (Bradesco) não consultada")
    if etapas["grm"]["status"] == "falha" and (transitadas or detran_fora):
        pendencias.append("GRM (Bradesco) não consultada")
    sem_documento = any(
        etapas[c]["status"] == "pulada" and etapas[c]["motivo"] == "documento (CPF/CNPJ) ausente"
        for c in ("multas_detran", "grt")
    )
    if sem_documento:
        pendencias.append("Documento (CPF/CNPJ) necessário para multas e GRT")
    if dados["nada_consta"].get("DIVIDA_ATIVA") == "SIM":
        pendencias.append("Dívida ativa: valor a confirmar")

    dados["multas"] = abertas
    dados["resumo"] = {
        "situacao": "parcial" if pendencias else "concluido",
        "ipva_centavos": ipva_c,
        "grt_centavos": grt_c,
        "transitadas_centavos": total_transitadas,
        "total_obrigatorio_centavos": total,
        "multas_transitadas": transitadas,
        "multas_nao_transitadas": nao_transitadas,
        "somente_bradesco": somente_bradesco,
        "pendencias": pendencias,
    }
    dados["alertas"] = _alertas(dados)
    dados["nada_consta_itens"] = _nada_consta_itens(etapas, dados)
    return {"etapas": etapas, "dados": dados, "aguardando_renavam": False}


def entregou_resultado(etapas: dict) -> bool:
    """True se ao menos uma fonte de situação ou débitos respondeu. Sem nenhuma, não há o que cobrar."""
    fontes = ("detran_cadastro", "nada_consta", "ipva", "multas_detran", "grm", "grt")
    return any(etapas[c]["status"] == "ok" for c in fontes)


def _alertas(dados: dict) -> list[str]:
    alertas = []
    detran = dados["detran"]
    if detran.get("gnv"):
        alertas.append("Veículo a GNV (gás natural)")
    gravame = detran.get("gravame")
    if gravame == "ativo":
        alertas.append("Gravame ativo")
    elif gravame == "inclusao_pendente":
        alertas.append("Gravame: inclusão pendente")
    elif gravame == "baixa_pendente":
        alertas.append("Gravame: baixa pendente")
    if detran.get("comunicacao") == "intencao_venda":
        alertas.append("Intenção de venda registrada")
    elif detran.get("comunicacao") == "comunicacao_venda":
        alertas.append("Comunicação de venda registrada (o proprietário pode ser o comprador)")
    if dados["proprietario"]["divergente"]:
        alertas.append("Nome do proprietário diferente entre SEFAZ e DETRAN")
    return alertas


def _nada_consta_itens(etapas: dict, dados: dict) -> list[dict]:
    status = etapas["nada_consta"]["status"]
    itens = []
    for chave, rotulo in FLAGS_NADA_CONSTA:
        if status == "ok":
            valor = dados["nada_consta"].get(chave)
            texto = {"SIM": "SIM", "NAO": "NÃO"}.get(valor, valor) if valor else "sem informação"
        elif status == "falha":
            texto = "não foi possível consultar"
        else:
            texto = "não consultado"
        itens.append({"chave": chave, "rotulo": rotulo, "valor": texto})
    return itens
