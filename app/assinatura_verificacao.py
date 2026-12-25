"""Conferência do PDF assinado, feita no próprio servidor.

Três resultados possíveis:
- recusado: o cliente precisa reenviar (não está assinado, foi alterado, CPF de outra pessoa);
- em_analise: há assinatura, mas algo não pôde ser confirmado. Um operador decide;
- assinado: tudo confirmado.

Na dúvida o resultado é em_analise, nunca assinado. Não substitui o relatório do validar.iti.gov.br
e não consulta revogação de certificado.
"""

import hashlib
import io
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from asn1crypto import core, pem, x509
from asn1crypto import cms
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.validation import validate_pdf_signature
from pyhanko.sign.validation.settings import KeyUsageConstraints
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext

logger = logging.getLogger(__name__)

PASTA_CERTIFICADOS = Path(__file__).parent / "certificados"
OID_CPF_ICP = "2.16.76.1.3.1"  # dados de pessoa física: nascimento (8) + CPF (11) + ...
# O certificado do gov.br traz "assinatura digital" mas não "não repúdio", que o pyHanko exige por padrão.
USO_DA_CHAVE = KeyUsageConstraints(key_usage={"digital_signature", "non_repudiation"})


@dataclass
class Resultado:
    status: str  # recusado | em_analise | assinado
    mensagem: str


def _recusar(mensagem: str) -> Resultado:
    return Resultado("recusado", mensagem)


def carregar_certificados() -> tuple[list, list]:
    """(raízes, intermediários) da pasta de certificados."""
    pasta = Path(os.getenv("ASSINATURA_CERTIFICADOS_DIR") or PASTA_CERTIFICADOS)
    raizes, outros = [], []
    for arquivo in sorted(pasta.glob("*")):
        if arquivo.suffix.lower() not in (".crt", ".cer", ".pem", ".der", ".p7b"):
            continue
        try:
            dados = arquivo.read_bytes()
            if pem.detect(dados):
                blocos = [der for _, _, der in pem.unarmor(dados, multiple=True)]
            else:
                blocos = [dados]
            certs = []
            for der in blocos:
                if arquivo.suffix.lower() == ".p7b":
                    certs += [c.chosen for c in cms.ContentInfo.load(der)["content"]["certificates"]]
                else:
                    certs.append(x509.Certificate.load(der))
            for cert in certs:
                (raizes if cert.self_signed in ("yes", "maybe") else outros).append(cert)
        except Exception:
            logger.warning("Certificado ilegível: %s", arquivo.name, exc_info=True)
    return raizes, outros


def cpf_do_certificado(cert: x509.Certificate) -> str | None:
    try:
        nomes = cert.subject_alt_name_value or []
        for nome in nomes:
            if nome.name != "other_name" or nome.chosen["type_id"].dotted != OID_CPF_ICP:
                continue
            valor = nome.chosen["value"]
            bruto = valor.parsed.native if hasattr(valor, "parsed") and valor.parsed is not None else valor.native
            if isinstance(bruto, bytes):
                bruto = bruto.decode("latin-1")
            cpf = str(bruto)[8:19]
            if re.fullmatch(r"\d{11}", cpf) and cpf != "0" * 11:
                return cpf
    except Exception:
        logger.warning("Não foi possível ler o CPF do certificado", exc_info=True)
    achado = re.search(r":(\d{11})$", str(cert.subject.native.get("common_name", "")))
    return achado.group(1) if achado else None


def _impressao(objeto, vistos: set, h) -> None:
    """Resume um objeto do PDF, seguindo referências."""
    if isinstance(objeto, generic.IndirectObject):
        chave = (objeto.idnum, objeto.generation)
        if chave in vistos:
            h.update(b"ciclo")
            return
        vistos.add(chave)
        _impressao(objeto.get_object(), vistos, h)
        vistos.discard(chave)
    elif isinstance(objeto, generic.DictionaryObject):
        for chave in sorted(objeto.keys()):
            if chave in ("/Parent", "/P", "/Length", "/Filter", "/DecodeParms"):
                continue
            h.update(str(chave).encode())
            _impressao(objeto.raw_get(chave), vistos, h)
        if isinstance(objeto, generic.StreamObject):
            h.update(objeto.data)
    elif isinstance(objeto, generic.ArrayObject):
        h.update(b"[")
        for i in range(len(objeto)):
            _impressao(objeto.raw_get(i), vistos, h)
        h.update(b"]")
    else:
        h.update(repr(objeto).encode())


def _paginas(leitor: PdfFileReader) -> list:
    """Para cada página: resumo do conteúdo visível e conjunto de anotações que não são assinatura."""
    paginas = []
    total = int(leitor.root["/Pages"]["/Count"])
    for i in range(total):
        referencia, herdados = leitor.find_page_for_modification(i)
        pagina = referencia.get_object()
        h = hashlib.sha256()
        for chave in ("/Contents", "/MediaBox", "/CropBox", "/Rotate"):
            if chave in pagina:
                _impressao(pagina.raw_get(chave), set(), h)
        _impressao(pagina["/Resources"] if "/Resources" in pagina else herdados, set(), h)
        anotacoes = set()
        for j in range(len(pagina["/Annots"]) if "/Annots" in pagina else 0):
            anotacao = pagina["/Annots"][j]
            if anotacao.get("/Subtype") == "/Widget" and _campo_de_assinatura(anotacao):
                continue
            a = hashlib.sha256()
            _impressao(anotacao, set(), a)
            anotacoes.add(a.hexdigest())
        paginas.append((h.hexdigest(), anotacoes))
    return paginas


def _campo_de_assinatura(anotacao) -> bool:
    campo = anotacao
    for _ in range(5):
        if "/FT" in campo:
            return campo["/FT"] == "/Sig"
        if "/Parent" not in campo:
            break
        campo = campo["/Parent"]
    return False


def pdf_utilizavel(conteudo: bytes) -> str | None:
    """Motivo para não aceitar o PDF enviado pelo despachante, ou None."""
    try:
        leitor = PdfFileReader(io.BytesIO(conteudo), strict=False)
        if leitor.encrypted:
            return "O PDF está protegido por senha. Salve sem senha e envie de novo."
        _paginas(leitor)
    except Exception:
        return "Não foi possível ler o PDF. Gere o arquivo de novo."
    return None


def verificar(enviado: bytes, anterior: bytes, cpf: str) -> Resultado:
    """`anterior` é o PDF que o sistema entregou a esta pessoa para assinar."""
    try:
        return _verificar(enviado, anterior, cpf)
    except Exception:
        logger.warning("PDF assinado não pôde ser lido", exc_info=True)
        return _recusar("Não foi possível ler este arquivo. Envie o PDF que o gov.br gerou, sem abrir e salvar de novo.")


def _verificar(enviado: bytes, anterior: bytes, cpf: str) -> Resultado:
    leitor = PdfFileReader(io.BytesIO(enviado), strict=False)
    antigo = PdfFileReader(io.BytesIO(anterior), strict=False)
    assinaturas = leitor.embedded_signatures
    ja_existiam = len(antigo.embedded_signatures)
    if len(assinaturas) <= ja_existiam:
        return _recusar(
            "Este arquivo não tem a sua assinatura. Envie o PDF que você baixou do gov.br depois de assinar."
        )

    preservado = enviado.startswith(anterior)
    if ja_existiam and not preservado:
        return _recusar(
            "A assinatura anterior não está preservada. Baixe o documento por este link, assine esse arquivo e envie."
        )

    duvidas = []
    paginas, paginas_antes = _paginas(leitor), _paginas(antigo)
    if len(paginas) != len(paginas_antes):
        return _recusar("Este não é o documento deste link: o número de páginas é diferente.")
    if any(a[0] != b[0] or a[1] != b[1] for a, b in zip(paginas, paginas_antes)):
        duvidas.append("o conteúdo das páginas não é idêntico ao enviado")
    if not preservado:
        duvidas.append("o arquivo foi reescrito e não começa igual ao enviado")

    raizes, intermediarios = carregar_certificados()
    contexto = ValidationContext(trust_roots=raizes, other_certs=intermediarios, allow_fetching=False)
    novas = assinaturas[ja_existiam:]
    cpfs = set()
    for indice, assinatura in enumerate(assinaturas):
        status = validate_pdf_signature(
            assinatura, contexto, key_usage_settings=USO_DA_CHAVE, skip_diff=True
        )
        if not (status.intact and status.valid):
            return _recusar("O arquivo foi alterado depois de assinado. Assine de novo e envie o PDF sem modificar.")
        if indice < ja_existiam:
            continue
        cpfs.add(cpf_do_certificado(assinatura.signer_cert))
        if not raizes:
            duvidas.append("certificados oficiais do gov.br ainda não instalados no servidor")
        elif not status.trusted:
            duvidas.append("a assinatura não é da cadeia gov.br instalada")

    if cpf not in cpfs:
        if None in cpfs:
            duvidas.append("não foi possível ler o CPF no certificado")
        else:
            return _recusar("A assinatura é de outro CPF. Entre no gov.br com a conta da pessoa indicada neste link.")
    if novas[-1].evaluate_signature_coverage() != SignatureCoverageLevel.ENTIRE_FILE:
        duvidas.append("há conteúdo acrescentado depois da assinatura")

    if duvidas:
        return Resultado("em_analise", "; ".join(dict.fromkeys(duvidas)))
    return Resultado("assinado", "Assinatura, CPF e documento conferidos.")
