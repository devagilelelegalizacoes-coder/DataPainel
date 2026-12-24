"""O que o cliente vê na consulta de multas RENAINF e comunicação de venda."""

import pytest

from app.consulta_formatter import montar_view

RETORNO = {"codigo": "1", "descricao": "CONSULTA CONCLUIDA COM SUCESSO"}
RESULTADO = {
    "data": {
        "veicular": {
            "bin_nacional": {"proprietario": {"nome": "FULANO", "documento": "12345678901"}},
            "comunicado_venda": {"quantidade_ocorrencias": "0", "status_retorno": RETORNO},
            "renainf": {
                "ocorrencias": [{"auto_infracao": "A1", "valor_infracao": "130,16"}],
                "status_retorno": RETORNO,
            },
        }
    }
}


def test_cpf_do_proprietario_e_mascarado():
    view = montar_view(RESULTADO)

    assert "12345678901" not in str(view)
    assert "***.***.***-01" in str(view)


def test_blocos_aparecem_sem_o_controle_do_fornecedor():
    titulos = [secao.titulo for secao in montar_view(RESULTADO).secoes]

    assert "Veicular · RENAINF · Ocorrências" in titulos
    assert "Veicular · Comunicado Venda" in titulos
    assert not any("Retorno" in titulo for titulo in titulos)


@pytest.mark.parametrize("chave", ["proprietario_documento", "documento_comprador", "documentoProprietario"])
def test_documento_de_pessoa_e_mascarado(chave):
    view = montar_view({"data": {chave: "12345678901"}})

    assert "12345678901" not in str(view)


def test_numero_de_documento_que_nao_e_de_pessoa_continua_visivel():
    view = montar_view({"data": {"numero_documento": "12345678901"}})

    assert "12345678901" in str(view)


@pytest.mark.parametrize(
    "chave",
    [
        "documentoproprietarioatual",  # Gravame
        "financedDocumentNumber",  # Gravame, histórico
        "agentDocumentNumber",
        "documentofinanceira",
        "numero_identificacao_faturado",  # Base Nacional
        "numero_identificacao_do_faturado",  # Base Estadual
        "documento_faturado",  # Agregados
        "numFaturado",  # Base Nacional V2
        "cgc_financeira",
        "cpfcnpj",
    ],
)
def test_documento_nos_campos_dos_fornecedores_e_mascarado(chave):
    for documento in ("12345678909", "11222333000181"):
        view = montar_view({"data": {"historico": [{chave: documento}], "bloco": {chave: documento}}})

        assert documento not in str(view)
        assert "***" in str(view)
