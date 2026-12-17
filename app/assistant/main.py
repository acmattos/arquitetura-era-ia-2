import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, db, guard, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("assistant.main")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    tracer = telemetry.tracer
    with tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.question", question)

        # Pergunta pessoal (saldo, benefícios do próprio colaborador) depende de quem pergunta e do momento:
        # nem lê nem grava os caches de resposta, que são por empresa e valem para todos os colaboradores.
        personal = hr.is_personal(question)
        span.set_attribute("app.personal", personal)

        cached = None
        if not personal:
            with tracer.start_as_current_span("cache.exact_lookup") as stage:
                cached = cache.get_exact(tenant_id, question)
                stage.set_attribute("app.cache.hit", cached is not None)
        if cached is not None:
            span.set_attribute("app.origin", "exact_cache")
            return {**cached, "origin": "exact_cache"}

        with tracer.start_as_current_span("embedding") as stage:
            stage.set_attribute("gen_ai.operation.name", "embeddings")
            stage.set_attribute("gen_ai.request.model", config.EMBEDDING_MODEL)
            embedding = llm.embed([question])[0]
        semantic = None
        if not personal:
            with tracer.start_as_current_span("cache.semantic_lookup") as stage:
                semantic = cache.get_semantic(tenant_id, embedding)
                stage.set_attribute("app.cache.hit", semantic is not None)
        if semantic is not None:
            response, similarity = semantic
            span.set_attribute("app.origin", "semantic_cache")
            span.set_attribute("app.semantic_similarity", similarity)
            return {**response, "origin": "semantic_cache"}

        employee = None
        if x_employee_id and personal:
            with tracer.start_as_current_span("hr.employee_lookup") as stage:
                employee = hr.get_employee(tenant_id, x_employee_id)
                stage.set_attribute("app.hr.found", employee is not None)
        with tracer.start_as_current_span("retrieval.search") as stage:
            chunks = retrieval.search(tenant_id, embedding)
            stage.set_attribute("app.retrieval.chunks", len(chunks))
        messages = build_messages(tenant_id, question, chunks, employee)
        with tracer.start_as_current_span(f"chat {config.CHAT_MODEL}") as stage:
            stage.set_attribute("gen_ai.operation.name", "chat")
            stage.set_attribute("gen_ai.provider.name", "openai")
            stage.set_attribute("gen_ai.request.model", config.CHAT_MODEL)
            if config.CAPTURE_CONTENT:
                stage.set_attribute("gen_ai.input.messages", json.dumps(messages, ensure_ascii=False))
            text, usage = llm.chat(messages)
            stage.set_attribute("gen_ai.usage.input_tokens", usage.get("prompt_tokens", 0))
            stage.set_attribute("gen_ai.usage.output_tokens", usage.get("completion_tokens", 0))
            stage.set_attribute("gen_ai.usage.cache_read.input_tokens",
                                (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        answer, cited = parse_model_output(text)

        # Segunda barreira: a resposta é validada por regras fixas antes de ir aos caches e ao colaborador,
        # mesmo que o conteúdo hostil tenha passado pela validação de publicação e o modelo o tenha obedecido.
        with tracer.start_as_current_span("output.guard") as stage:
            violations = guard.check_answer(answer)
            stage.set_attribute("app.guard.blocked", bool(violations))
            if violations:
                stage.set_attribute("app.guard.rules", ",".join(violations))
        if violations:
            log.warning("resposta bloqueada tenant=%s regras=%s", tenant_id, violations)
            answer, cited = guard.SAFE_ANSWER, []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if not personal and not violations:
            with tracer.start_as_current_span("cache.store"):
                cache.put_exact(tenant_id, question, response)
                cache.put_semantic(tenant_id, question, embedding, response)

        span.set_attribute("app.origin", "model")
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.answer", answer)
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    rules = guard.check_document(body.title, body.content)
    if rules:
        # Nada é gravado, indexado nem invalidado, e o conteúdo hostil não é reproduzido na resposta.
        log.warning("documento rejeitado tenant=%s doc_id=%s regras=%s", tenant_id, body.doc_id, rules)
        raise HTTPException(status_code=422, detail={
            "mensagem": "Documento rejeitado: o título ou o conteúdo contém texto que não pode ser publicado.",
            "regras": rules})
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    summary = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)  # depois do índice atualizado: nenhuma resposta antiga sobrevive
    return {"doc_id": body.doc_id, "reindex": summary}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    summary = knowledge.reindex(tenant_id)
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": doc_id, "reindex": summary}
