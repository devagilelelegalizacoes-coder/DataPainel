import json
import re
import unicodedata
from dataclasses import dataclass, field


# Dados da conta da API e identificadores técnicos: nunca mostrar ao cliente (tela, PDF e JSON técnico).
# Comparação feita sobre a chave normalizada (sem acento, sem maiúsculas, sem "-", "_" ou espaço).
CHAVES_OCULTAS = {
    "balance", "saldo", "saldocentavos", "balancecents",
    "email", "usuario", "user", "token", "accesstoken", "senha", "password", "authorization",
    "id", "uuid", "idconsulta",
}

# Campos de controle da resposta, ocultados só no topo quando não há bloco "data".
CONTROLE_TOPO = {"error", "message", "statuscode", "code", "execucaototal", "success"}

# Tradução de cada palavra de uma chave técnica para um rótulo em português.
ROTULOS_TOKENS = {
    "cpf": "CPF", "cnpj": "CNPJ", "uf": "UF", "cep": "CEP", "rg": "RG", "ipva": "IPVA",
    "crlv": "CRLV", "renavam": "Renavam", "fipe": "FIPE", "dpvat": "DPVAT", "km": "KM",
    "placa": "Placa", "chassi": "Chassi", "cor": "Cor", "ano": "Ano", "nome": "Nome",
    "fab": "Fabricação", "fabricacao": "Fabricação", "mod": "Modelo", "modelo": "Modelo",
    "marca": "Marca", "combustivel": "Combustível", "categoria": "Categoria",
    "especie": "Espécie", "tipo": "Tipo", "municipio": "Município", "cidade": "Cidade",
    "endereco": "Endereço", "bairro": "Bairro", "logradouro": "Logradouro", "numero": "Número",
    "complemento": "Complemento", "telefone": "Telefone", "situacao": "Situação",
    "restricao": "Restrição", "restricoes": "Restrições", "debito": "Débito", "debitos": "Débitos",
    "multa": "Multa", "multas": "Multas", "proprietario": "Proprietário", "veiculo": "Veículo",
    "valor": "Valor", "data": "Data", "vencimento": "Vencimento", "pagamento": "Pagamento",
    "total": "Total", "taxa": "Taxa", "preco": "Preço", "quantidade": "Quantidade",
    "qtd": "Quantidade", "descricao": "Descrição", "observacao": "Observação",
    "licenciamento": "Licenciamento", "gravame": "Gravame", "leilao": "Leilão",
    "financiamento": "Financiamento", "instituicao": "Instituição", "atual": "Atual",
    "anterior": "Anterior", "historico": "Histórico", "ultimo": "Último", "ultima": "Última",
    "potencia": "Potência", "cilindrada": "Cilindrada", "lotacao": "Lotação", "eixos": "Eixos",
    "peso": "Peso", "cambio": "Câmbio", "motor": "Motor", "documento": "Documento",
    "observacoes": "Observações", "status": "Situação", "ativo": "Ativo",
    "codigo": "Código", "pais": "País", "estado": "Estado", "sigla": "Sigla",
    "renainf": "RENAINF", "renajud": "RENAJUD", "ocorrencias": "Ocorrências",
    "ocorrencia": "Ocorrência", "infracao": "Infração", "comunicado": "Comunicado",
    "emissao": "Emissão", "exercicio": "Exercício", "parcelas": "Parcelas", "parcela": "Parcela",
    "juros": "Juros", "desconto": "Desconto", "montante": "Montante", "tarifa": "Tarifa",
    "renovacao": "Renovação", "transferencia": "Transferência", "faturamento": "Faturamento",
}
CONECTIVOS = {"de", "da", "do", "das", "dos", "e", "em"}

# Campos em reais (R$). Palavras que indicam contagem nunca são tratadas como dinheiro.
PALAVRAS_DINHEIRO = {"valor", "preco", "custo", "total", "multa", "multas", "debito", "debitos",
                     "ipva", "tarifa", "montante", "desconto", "dpvat", "juros", "parcela", "parcelas"}
PALAVRAS_DINHEIRO_FORTES = {"valor", "preco", "custo", "tarifa", "montante", "ipva", "dpvat"}
PALAVRAS_CONTAGEM = {"quantidade", "qtd", "numero", "codigo", "ano", "parcelas", "exercicio"}

# Palavras que indicam que um campo "documento" é o CPF/CNPJ de alguém.
PALAVRAS_PESSOA = {"proprietario", "comprador", "vendedor", "financiado", "arrendatario", "infrator", "condutor"}

# Nomes de campo dos fornecedores que trazem CPF/CNPJ sem dizer "cpf", "cnpj" ou separar as palavras.
# Comparação sobre a chave normalizada.
CHAVES_DOCUMENTO = {
    "documentoproprietarioatual", "documentofinanceira", "financeddocumentnumber", "agentdocumentnumber",
    "documentofaturado", "numfaturado", "numeroidentificacaofaturado", "numeroidentificacaodofaturado",
    "numeroidentificacaoimportador", "identimportadora", "cgcfinanceira", "docfaturado",
}

REGEX_DATA_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")
REGEX_DINHEIRO_TEXTO = re.compile(r"^-?\d+(?:\.\d{3})*,\d{2}$|^-?\d+\.\d{2}$")


def _normalizar(texto) -> str:
    s = unicodedata.normalize("NFKD", str(texto))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _tokens(chave) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(chave))
    s = re.sub(r"[_\-\s]+", " ", s).strip()
    return s.split(" ") if s else []


def humanizar_chave(chave: str) -> str:
    partes: list[str] = []
    for i, palavra in enumerate(_tokens(chave)):
        norm = _normalizar(palavra)
        if norm in ROTULOS_TOKENS:
            partes.append(ROTULOS_TOKENS[norm])
        elif i > 0 and norm in CONECTIVOS:
            partes.append(norm)
        else:
            partes.append(palavra[:1].upper() + palavra[1:].lower())
    return " ".join(partes) or str(chave)


def _chave_oculta(chave) -> bool:
    return _normalizar(chave) in CHAVES_OCULTAS


def _palavras_normalizadas(chave) -> set[str]:
    return {_normalizar(t) for t in _tokens(chave)}


def _brl(numero: float) -> str:
    texto = f"{abs(numero):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    sinal = "-" if numero < 0 else ""
    return f"R$ {sinal}{texto}"


def mascarar_documento(valor) -> str | None:
    """CPF e CNPJ mascarados para o cliente: só os dois últimos dígitos aparecem."""
    digitos = re.sub(r"\D", "", str(valor or ""))
    if len(digitos) == 11:
        return f"***.***.***-{digitos[-2:]}"
    if len(digitos) == 14:
        return f"**.***.***/****-{digitos[-2:]}"
    return None


def _documento_mascarado(chave, valor):
    palavras = _palavras_normalizadas(chave)
    # O CPF/CNPJ também chega como "documento" (CSV Completa) ou "proprietario_documento".
    # "Documento" de outra coisa (ex.: número de guia) continua visível.
    de_pessoa = "documento" in palavras and (palavras == {"documento"} or palavras & PALAVRAS_PESSOA)
    normalizada = _normalizar(chave)
    do_fornecedor = normalizada in CHAVES_DOCUMENTO or "cpf" in normalizada or "cnpj" in normalizada
    if (do_fornecedor or de_pessoa) and isinstance(valor, (str, int)):
        return mascarar_documento(valor)
    return None


def _formatar_valor(chave, valor) -> str:
    mascarado = _documento_mascarado(chave, valor)
    if mascarado:
        return mascarado
    palavras = _palavras_normalizadas(chave)
    dinheiro = bool(palavras & PALAVRAS_DINHEIRO) and not (palavras & PALAVRAS_CONTAGEM)

    if isinstance(valor, bool):
        return "SIM" if valor else "NÃO"

    if isinstance(valor, int) and dinheiro and palavras & PALAVRAS_DINHEIRO_FORTES:
        return _brl(float(valor))

    if isinstance(valor, float) and dinheiro:
        return _brl(valor)

    if isinstance(valor, str):
        texto = valor.strip()
        if texto.lower() in ("true", "false"):
            return "SIM" if texto.lower() == "true" else "NÃO"
        m = REGEX_DATA_ISO.match(texto)
        if m:
            return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
        if dinheiro and REGEX_DINHEIRO_TEXTO.match(texto):
            numero = texto.replace(".", "").replace(",", ".") if "," in texto else texto
            return _brl(float(numero))

    return str(valor)


@dataclass
class Secao:
    titulo: str
    campos: list[tuple[str, str]] = field(default_factory=list)
    itens: list[str] = field(default_factory=list)
    # Lista de objetos (ex.: débitos, proprietários): colunas em português e linhas já formatadas.
    colunas: list[str] = field(default_factory=list)
    linhas: list[list[str]] = field(default_factory=list)


@dataclass
class ConsultaView:
    campos_principais: list[tuple[str, str]]
    secoes: list[Secao]
    json_tecnico: str = ""


def _valor_vazio(valor) -> bool:
    return valor is None or valor == "" or valor == {} or valor == []


def _retorno_sem_problema(chave, valor) -> bool:
    """Controle interno do fornecedor ("consulta concluída"): não interessa ao cliente."""
    return _normalizar(chave) == "statusretorno" and isinstance(valor, dict) and str(valor.get("codigo")) == "1"


def _texto_celula(chave, valor) -> str:
    if isinstance(valor, dict):
        partes = [
            f"{humanizar_chave(k)}: {_texto_celula(k, v)}"
            for k, v in valor.items()
            if not _chave_oculta(k) and not _valor_vazio(v)
        ]
        return " · ".join(partes)
    if isinstance(valor, list):
        return "; ".join(_texto_celula(chave, v) for v in valor if not _valor_vazio(v))
    return _formatar_valor(chave, valor)


def _adicionar_lista(chave, lista: list, titulo: str, secoes: list[Secao]) -> None:
    itens = [_formatar_valor(chave, v) for v in lista if not isinstance(v, (dict, list)) and not _valor_vazio(v)]

    colunas: list[str] = []
    linhas_dict: list[dict[str, str]] = []
    for obj in lista:
        if not isinstance(obj, dict):
            continue
        linha: dict[str, str] = {}
        for k, v in obj.items():
            if _chave_oculta(k) or _valor_vazio(v):
                continue
            rotulo = humanizar_chave(k)
            if rotulo not in colunas:
                colunas.append(rotulo)
            linha[rotulo] = _texto_celula(k, v)
        if linha:
            linhas_dict.append(linha)

    linhas = [[linha.get(c, "—") for c in colunas] for linha in linhas_dict]
    if itens or linhas:
        secoes.append(Secao(titulo=titulo, itens=itens, colunas=colunas, linhas=linhas))


def _percorrer(
    dados: dict,
    secoes: list[Secao],
    campos_principais: list[tuple[str, str]],
    topo: bool,
    prefixo: str,
    controle_topo: bool = False,
) -> None:
    campos_aqui: list[tuple[str, str]] = []

    for chave, valor in dados.items():
        if _chave_oculta(chave):
            continue
        if topo and controle_topo and _normalizar(chave) in CONTROLE_TOPO:
            continue
        if _valor_vazio(valor) or _retorno_sem_problema(chave, valor):
            continue

        label = humanizar_chave(chave)

        if isinstance(valor, dict):
            novo_prefixo = label if not prefixo else f"{prefixo} · {label}"
            _percorrer(valor, secoes, campos_principais, topo=False, prefixo=novo_prefixo)
        elif isinstance(valor, list):
            titulo = label if not prefixo else f"{prefixo} · {label}"
            _adicionar_lista(chave, valor, titulo, secoes)
        else:
            campos_aqui.append((label, _formatar_valor(chave, valor)))

    if campos_aqui:
        if topo:
            campos_principais.extend(campos_aqui)
        else:
            secoes.append(Secao(titulo=prefixo or "Detalhes", campos=campos_aqui))


def _sem_dados_ocultos(obj):
    if isinstance(obj, dict):
        return {
            k: (_documento_mascarado(k, v) or _sem_dados_ocultos(v))
            for k, v in obj.items() if not _chave_oculta(k)
        }
    if isinstance(obj, list):
        return [_sem_dados_ocultos(v) for v in obj]
    return obj


def dados_visiveis(resultado):
    """O resultado sem dados da conta do fornecedor e com CPF/CNPJ mascarado."""
    return _sem_dados_ocultos(resultado)


def json_tecnico(resultado) -> str:
    """JSON original para suporte, sem dados da conta e identificadores."""
    if resultado is None:
        return ""
    return json.dumps(_sem_dados_ocultos(resultado), ensure_ascii=False, indent=2, default=str)


def montar_view(resultado: dict | None) -> ConsultaView:
    if not resultado:
        return ConsultaView(campos_principais=[], secoes=[])

    tem_data = isinstance(resultado, dict) and "data" in resultado
    dados = resultado.get("data", resultado) if isinstance(resultado, dict) else {}
    if not isinstance(dados, dict):
        return ConsultaView(campos_principais=[], secoes=[], json_tecnico=json_tecnico(resultado))

    campos_principais: list[tuple[str, str]] = []
    secoes: list[Secao] = []
    _percorrer(dados, secoes, campos_principais, topo=True, prefixo="", controle_topo=not tem_data)

    return ConsultaView(
        campos_principais=campos_principais,
        secoes=secoes,
        json_tecnico=json_tecnico(resultado),
    )
