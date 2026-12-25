import os

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.assinaturas import limpar_abandonados
from app.database import close_pool, init_db
from app.orcamento import marcar_interrompidos
from app.routers import admin, api, auth, chat, consultas, creditos, dashboard, operador, orcamento
from app.routers import assinaturas as assinaturas_router

load_dotenv()

app = FastAPI(title="APIBrasil - Consulta de Veículos")

secret_key = os.getenv("SESSION_SECRET_KEY")
if not secret_key:
    raise RuntimeError("SESSION_SECRET_KEY não configurado no ambiente (.env)")

app.add_middleware(SessionMiddleware, secret_key=secret_key)
app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(consultas.router)
app.include_router(admin.router)
app.include_router(creditos.router)
app.include_router(operador.router)
app.include_router(chat.router)
app.include_router(orcamento.router)
app.include_router(api.router)
app.include_router(assinaturas_router.router)


@app.on_event("startup")
def on_startup():
    init_db()
    marcar_interrompidos()
    limpar_abandonados()


@app.on_event("shutdown")
def on_shutdown():
    close_pool()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def root():
    return """<!doctype html>
<html lang="pt-br"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=/login"></head>
<body>Redirecionando para <a href="/login">/login</a>...</body></html>"""
