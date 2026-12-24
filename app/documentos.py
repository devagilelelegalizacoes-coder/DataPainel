"""Validação e entrega de documentos enviados por usuários.

O nome e o Content-Type de um upload são escolhidos por quem envia e não provam nada. O tipo é
sempre decidido pelo conteúdo, tanto ao receber quanto ao servir. Por isso os documentos gravados
antes desta validação também são entregues com segurança, sem migração no banco.
"""

import io
from pathlib import PurePosixPath
from urllib.parse import quote

from fastapi import Response, UploadFile
from PIL import Image

TAMANHO_MAX_DOCUMENTO = 8 * 1024 * 1024  # 8MB antes de comprimir

# Valor do atributo accept dos formulários. Lista tipos explícitos em vez de image/* para que o
# iPhone converta fotos HEIC em JPEG ao enviar.
ACCEPT_DOCUMENTOS = "application/pdf,image/jpeg,image/png,image/webp,.pdf,.jpg,.jpeg,.png,.webp"

MENSAGEM_TIPO_INVALIDO = "Arquivo não aceito. Envie um PDF ou uma imagem JPG, PNG ou WEBP."

# MPO é o JPEG com mais de uma imagem embutida que alguns celulares geram.
_FORMATOS_IMAGEM = {"JPEG": "image/jpeg", "MPO": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}

_EXTENSOES = {
    "application/pdf": (".pdf",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
    "image/webp": (".webp",),
}

# Extensões mantidas no download de arquivos antigos que hoje não seriam aceitos. Qualquer outra
# (.html, .svg, .js, .exe...) recebe .bin, para não abrir com um clique no computador do operador.
_EXTENSOES_DOWNLOAD = {
    ".heic", ".heif", ".avif", ".gif", ".bmp", ".tif", ".tiff",
    ".doc", ".docx", ".xls", ".xlsx", ".odt", ".ods", ".csv", ".txt", ".zip", ".rar",
}


class DocumentoInvalidoError(Exception):
    """Documento recusado. A mensagem pode ser mostrada ao usuário."""


def detectar_tipo(conteudo: bytes) -> str | None:
    """Tipo MIME do documento pelo conteúdo, ou None se não for PDF nem imagem aceita."""
    # Alguns geradores deixam BOM ou linha em branco antes do cabeçalho do PDF.
    if conteudo[:64].lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"%PDF-"):
        return "application/pdf" if b"%%EOF" in conteudo else None
    try:
        with Image.open(io.BytesIO(conteudo), formats=("JPEG", "PNG", "WEBP")) as imagem:
            formato = imagem.format
            imagem.verify()
    except Exception:  # o Pillow levanta tipos variados para arquivo corrompido ou malicioso
        return None
    return _FORMATOS_IMAGEM.get(formato)


async def ler_documento(arquivo: UploadFile) -> tuple[bytes, str]:
    """Lê e valida um upload. Retorna (conteúdo, tipo detectado) ou levanta DocumentoInvalidoError."""
    return _validar(await arquivo.read(TAMANHO_MAX_DOCUMENTO + 1))


def ler_documento_sync(arquivo: UploadFile) -> tuple[bytes, str]:
    """Igual a ler_documento, para rotas que já rodam numa thread."""
    return _validar(arquivo.file.read(TAMANHO_MAX_DOCUMENTO + 1))


def _validar(conteudo: bytes) -> tuple[bytes, str]:
    if not conteudo:
        raise DocumentoInvalidoError("O arquivo enviado está vazio.")
    if len(conteudo) > TAMANHO_MAX_DOCUMENTO:
        raise DocumentoInvalidoError("Arquivo muito grande (máximo 8MB).")
    tipo = detectar_tipo(conteudo)
    if tipo is None:
        raise DocumentoInvalidoError(MENSAGEM_TIPO_INVALIDO)
    return conteudo, tipo


def _nome_seguro(nome: str | None, tipo: str | None) -> str:
    nome = (nome or "").replace("\\", "/").rsplit("/", 1)[-1]
    nome = "".join(c for c in nome if c.isprintable()).strip() or "documento"
    extensao = PurePosixPath(nome).suffix.lower()
    if tipo is None:
        return nome if extensao in _EXTENSOES_DOWNLOAD else f"{nome}.bin"
    return nome if extensao in _EXTENSOES[tipo] else nome + _EXTENSOES[tipo][0]


def resposta_documento(conteudo: bytes, nome: str | None, baixar: bool = False) -> Response:
    """Entrega um documento armazenado. O que não for PDF ou imagem aceita só pode ser baixado."""
    tipo = detectar_tipo(conteudo)
    disposicao = "attachment" if baixar or tipo is None else "inline"
    return Response(
        content=conteudo,
        media_type=tipo or "application/octet-stream",
        headers={
            "Content-Disposition": f"{disposicao}; filename*=UTF-8''{quote(_nome_seguro(nome, tipo), safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
