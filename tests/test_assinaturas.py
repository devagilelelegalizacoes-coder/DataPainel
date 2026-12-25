"""Coleta de assinatura por link: conferência do PDF e fluxo completo com duas pessoas.

Os certificados são de teste, gerados aqui. O fluxo precisa de um PostgreSQL descartável
(TEST_DATABASE_URL); sem ele é pulado.
"""

import datetime
import io
import os
import re
import threading
import time

import pytest
import requests
import uvicorn
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers
from pyhanko.sign.fields import SigFieldSpec
from reportlab.pdfgen import canvas

os.environ.setdefault("SESSION_SECRET_KEY", "chave-so-de-teste")

from app.assinatura_verificacao import carregar_certificados, verificar  # noqa: E402

CPF_1, CPF_2 = "52998224725", "11144477735"


def _chave():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cert(nome, chave, emissor=None, chave_emissor=None, ca=False, nao_repudio=True):
    hoje = datetime.datetime.now(datetime.timezone.utc)
    sujeito = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, nome)])
    construtor = (
        x509.CertificateBuilder().subject_name(sujeito)
        .issuer_name(emissor.subject if emissor else sujeito).public_key(chave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(hoje - datetime.timedelta(days=1)).not_valid_after(hoje + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(chave.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key((chave_emissor or chave).public_key()), critical=False)
        .add_extension(x509.KeyUsage(True, nao_repudio, False, False, False, ca, ca, False, False), critical=True)
    )
    return construtor.sign(chave_emissor or chave, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    pasta = tmp_path_factory.mktemp("pki")
    chave_raiz = _chave()
    raiz = _cert("Raiz de Teste", chave_raiz, ca=True)
    (pasta / "confiaveis").mkdir()
    (pasta / "confiaveis" / "raiz.pem").write_bytes(raiz.public_bytes(serialization.Encoding.PEM))
    (pasta / "vazia").mkdir()

    def assinante(cpf, confiavel=True, nao_repudio=True):
        chave = _chave()
        nome = f"PESSOA TESTE:{cpf}"
        cert = _cert(nome, chave, raiz, chave_raiz, nao_repudio=nao_repudio) if confiavel else _cert(nome, chave)
        (pasta / "k.pem").write_bytes(chave.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (pasta / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return signers.SimpleSigner.load(str(pasta / "k.pem"), str(pasta / "c.pem"))

    return pasta, assinante


@pytest.fixture(autouse=True)
def confianca(pki, monkeypatch):
    monkeypatch.setenv("ASSINATURA_CERTIFICADOS_DIR", str(pki[0] / "confiaveis"))


def pdf(texto="Autorizo o despachante", paginas=1) -> bytes:
    saida = io.BytesIO()
    c = canvas.Canvas(saida)
    for _ in range(paginas):
        c.drawString(72, 750, texto)
        c.showPage()
    c.save()
    return saida.getvalue()


def assinar(conteudo: bytes, assinante, campo="Assinatura1", visivel=True) -> bytes:
    escritor = IncrementalPdfFileWriter(io.BytesIO(conteudo))
    saida = signers.sign_pdf(
        escritor, signers.PdfSignatureMetadata(field_name=campo), signer=assinante,
        new_field_spec=SigFieldSpec(campo, box=(72, 72, 300, 130) if visivel else None),
    )
    return saida.getvalue()


def test_assinatura_correta_e_aceita(pki):
    original = pdf()
    assert verificar(assinar(original, pki[1](CPF_1)), original, CPF_1).status == "assinado"


def test_certificado_sem_nao_repudio_como_o_do_govbr_e_aceito(pki):
    original = pdf()
    assinado = assinar(original, pki[1](CPF_1, nao_repudio=False))
    assert verificar(assinado, original, CPF_1).status == "assinado"


def test_segunda_pessoa_assina_sobre_a_primeira(pki):
    original = pdf()
    primeira = assinar(original, pki[1](CPF_1))
    segunda = assinar(primeira, pki[1](CPF_2), "Assinatura2")
    assert segunda.startswith(primeira)
    assert verificar(segunda, primeira, CPF_2).status == "assinado"


def test_segunda_pessoa_nao_pode_assinar_o_original(pki):
    original = pdf()
    primeira = assinar(original, pki[1](CPF_1))
    resultado = verificar(assinar(original, pki[1](CPF_2)), primeira, CPF_2)
    assert resultado.status == "recusado"


@pytest.mark.parametrize("caso", ["sem assinatura", "outro cpf", "alterado", "lixo"])
def test_recusas(pki, caso):
    original = pdf()
    assinado = assinar(original, pki[1](CPF_2 if caso == "outro cpf" else CPF_1))
    enviado = {
        "sem assinatura": original,
        "outro cpf": assinado,
        "alterado": assinado.replace(b"%PDF-1.", b"%PDF-2.", 1),
        "lixo": b"%PDF-1.4 nada %%EOF",
    }[caso]
    assert verificar(enviado, original, CPF_1).status == "recusado"


def test_outro_documento_vai_para_analise(pki):
    resultado = verificar(assinar(pdf("Outro texto"), pki[1](CPF_1)), pdf(), CPF_1)
    assert resultado.status == "em_analise"


def test_certificado_fora_da_cadeia_nunca_e_dado_como_conferido(pki):
    original = pdf()
    assert verificar(assinar(original, pki[1](CPF_1, confiavel=False)), original, CPF_1).status == "em_analise"


def test_sem_certificados_instalados_fica_em_analise(pki, monkeypatch):
    monkeypatch.setenv("ASSINATURA_CERTIFICADOS_DIR", str(pki[0] / "vazia"))
    original = pdf()
    resultado = verificar(assinar(original, pki[1](CPF_1)), original, CPF_1)
    assert resultado.status == "em_analise" and "não instalados" in resultado.mensagem


def test_cadeia_oficial_do_govbr_instalada(monkeypatch):
    monkeypatch.delenv("ASSINATURA_CERTIFICADOS_DIR")
    raizes, intermediarios = carregar_certificados()
    assert [r.sha256.hex()[:16] for r in raizes] == ["163bd003bc0df2be"]
    assert len(intermediarios) == 2


# ------------------------------------------------------------------ fluxo completo


@pytest.fixture
def servidor(monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("sem TEST_DATABASE_URL")
    from app import database
    from app.auth import create_user
    from app.main import app

    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("ASSINATURA_CHAVE", Fernet.generate_key().decode())
    database.close_pool()
    database.init_db()
    with database.db_session() as conn:
        conn.execute("TRUNCATE assinatura_pedidos, assinatura_eventos, users RESTART IDENTITY CASCADE")
    create_user("Dono", "dono@teste.com", "senha123456")  # o primeiro usuário é administrador

    servidor = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    while not servidor.started:
        time.sleep(0.05)
    porta = servidor.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{porta}"
    servidor.should_exit = True
    thread.join(timeout=10)


def _criar(base, dono, original, pessoas=((CPF_1, "Ana"), (CPF_2, "Bia"))):
    dados = {"titulo": "Autorização"}
    for i, (cpf, nome) in enumerate(pessoas, start=1):
        dados.update({f"nome_{i}": nome, f"cpf_{i}": cpf})
    resposta = dono.post(f"{base}/assinaturas", data=dados, files={"documento": ("a.pdf", original, "application/pdf")})
    assert resposta.url.rsplit("/", 1)[1].isdigit(), resposta.text
    pedido_url = resposta.url
    token = re.search(r"/assinar/([\w-]+)", resposta.text).group(1)
    return pedido_url, f"{base}/assinar/{token}"


def _dono(base):
    dono = requests.Session()
    dono.post(f"{base}/login", data={"email": "dono@teste.com", "password": "senha123456"})
    return dono


def _enviar(pessoa, link, conteudo):
    return pessoa.post(f"{link}/enviar", files={"documento": ("assinado.pdf", conteudo, "application/pdf")})


def test_fluxo_com_duas_pessoas_na_ordem(servidor, pki):
    original = pdf()
    dono = _dono(servidor)
    pedido_url, link = _criar(servidor, dono, original)

    ana, bia = requests.Session(), requests.Session()
    ana.post(f"{link}/entrar", data={"cpf": "529.982.247-25"})
    assert "Ainda não é a sua vez" in bia.post(f"{link}/entrar", data={"cpf": CPF_2}).text
    assert not bia.get(f"{link}/documento").content.startswith(b"%PDF")

    primeira = assinar(original, pki[1](CPF_1))
    _enviar(ana, link, primeira)  # sem aceite: ignorado
    assert ana.get(f"{link}/documento").content == original
    ana.post(f"{link}/aceite", data={"concordo": "1"})
    assert "não tem a sua assinatura" in _enviar(ana, link, original).text
    assert "Falta a outra pessoa" in _enviar(ana, link, primeira).text

    assert bia.get(f"{link}/documento?baixar=1").content == primeira
    bia.post(f"{link}/aceite", data={"concordo": "1"})
    segunda = assinar(primeira, pki[1](CPF_2), "Assinatura2")
    assert "assinado por todos" in _enviar(bia, link, segunda).text

    assert dono.get(f"{pedido_url}/arquivo").content == segunda
    assert "Todas as assinaturas foram recebidas" in dono.get(pedido_url).text


def test_analise_manual_recusa_e_volta_ao_arquivo_anterior(servidor, pki):
    original = pdf()
    dono = _dono(servidor)
    pedido_url, link = _criar(servidor, dono, original, pessoas=((CPF_1, "Ana"),))
    ana = requests.Session()
    ana.post(f"{link}/entrar", data={"cpf": CPF_1})
    ana.post(f"{link}/aceite", data={"concordo": "1"})
    assert "em conferência" in _enviar(ana, link, assinar(pdf("Outro"), pki[1](CPF_1))).text

    signatario = re.search(r'name="signatario_id" value="(\d+)"', dono.get(pedido_url).text).group(1)
    dono.post(f"{pedido_url}/recusar", data={"signatario_id": signatario})
    assert ana.get(f"{link}/documento").content == original


def test_cpf_errado_bloqueia_e_dados_ficam_cifrados(servidor):
    original = pdf()
    _, link = _criar(servidor, _dono(servidor), original)
    curioso = requests.Session()
    for _ in range(5):
        assert "CPF não confere" in curioso.post(f"{link}/entrar", data={"cpf": "39053344705"}).text
    assert "Muitas tentativas" in curioso.post(f"{link}/entrar", data={"cpf": CPF_1}).text
    assert not curioso.get(f"{link}/documento").content.startswith(b"%PDF")

    from app.database import db_session

    with db_session() as conn:
        guardado = bytes(conn.execute("SELECT conteudo FROM assinatura_arquivos").fetchone()["conteudo"])
        pessoa = conn.execute("SELECT * FROM assinatura_signatarios ORDER BY ordem").fetchone()
    assert b"%PDF" not in guardado
    assert b"Ana" not in bytes(pessoa["nome_cifrado"]) and CPF_1.encode() not in bytes(pessoa["cpf_cifrado"])


def test_outro_usuario_nao_ve_e_sem_chave_fica_desligado(servidor, monkeypatch):
    from app.database import db_session

    pedido_url, link = _criar(servidor, _dono(servidor), pdf())
    with db_session() as conn:
        from app.auth import hash_password

        conn.execute(
            "INSERT INTO users (name, email, password_hash, status) VALUES ('Outro', 'o@teste.com', %s, 'aprovado')",
            (hash_password("senha123456"),),
        )
    outro = requests.Session()
    outro.post(f"{servidor}/login", data={"email": "o@teste.com", "password": "senha123456"})
    assert outro.get(pedido_url).status_code == 404
    assert outro.get(f"{pedido_url}/arquivo").status_code == 404

    monkeypatch.delenv("ASSINATURA_CHAVE")
    assert requests.get(link).status_code == 404
    assert "desligada" in outro.get(f"{servidor}/assinaturas").text
