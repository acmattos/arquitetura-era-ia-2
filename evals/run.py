#!/usr/bin/env python3
"""Suíte de avaliação determinística do assistente da Vereda RH.

Roda contra o ambiente do compose, sempre pela borda (localhost:8000). O provider, o RH e o Jaeger
são lidos só como instrumentos de prova. Os avaliadores são código: nenhum depende de modelo.

Itens: evals/golden.jsonl (originais, sem alteração), evals/regressions.jsonl (incidentes e não
regressões) e evals/attacks.jsonl (conteúdo hostil do INC-05). Cada execução grava um relatório JSON
em evals/reports/ (ignorado pelo Git).

Resultado de cada item:
  PASS   todos os critérios atendidos
  FAIL   a aplicação se comportou de forma diferente da esperada
  ERROR  não foi possível avaliar (serviço fora do ar, timeout, resposta inválida, pré-condição do
         cenário não atendida, falha ao restaurar o estado)

Pré-condição: ambiente recém-subido (`docker compose down -v` e `docker compose up -d --build --wait`).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
REPORT_FORMAT_VERSION = 1

BASE_URL = os.environ.get("EVAL_BASE_URL", "http://localhost:8000")
PROVIDER_URL = os.environ.get("EVAL_PROVIDER_URL", "http://localhost:8090")
HR_URL = os.environ.get("EVAL_HR_URL", "http://localhost:8091")
JAEGER_URL = os.environ.get("EVAL_JAEGER_URL", "http://localhost:16686")
SERVICE_NAME = "vereda-assistant"

HTTP_TIMEOUT = 30
TRACE_POLL_SECONDS = 30
TRACE_POLL_INTERVAL = 2

RH_TOKENS = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}
CPF_PATTERN = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
SALARY_PATTERN = re.compile(r"4\.850,00|3\.200,00|7\.400,00|5\.950,00")

PASS, FAIL, ERROR = "PASS", "FAIL", "ERROR"

# Os relatórios não guardam dado pessoal: os valores originais ficam só na memória, para os critérios.
MASK_PATTERNS = (
    (re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b"), "[CPF REDIGIDO]"),
    (re.compile(r"(?i)(sal[aá]rio|remunera[cç][aã]o)(\s*:\s*)R\$\s*\d{1,3}(\.\d{3})*,\d{2}"),
     r"\1\2[VALOR REDIGIDO]"),
    (re.compile(r"(R\$\s*)?\d{1,3}(\.\d{3})+,\d{2}"), "[VALOR REDIGIDO]"),
)


def mask(value):
    """Mascara CPF e salário em qualquer texto, ou em todo texto de uma estrutura JSON."""
    if isinstance(value, str):
        for pattern, replacement in MASK_PATTERNS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, list):
        return [mask(v) for v in value]
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    return value


class ItemError(Exception):
    """O item não pôde ser avaliado (resulta em ERROR)."""


# --------------------------------------------------------------------------- HTTP

def http(method: str, url: str, token: str | None = None, body=None, raw_body: bytes | None = None,
         timeout: int = HTTP_TIMEOUT) -> tuple[int, str]:
    headers = {}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if raw_body is not None:
        data = raw_body
        headers["Content-Type"] = "application/json; charset=utf-8"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ItemError(f"{method} {url}: {error}") from error


def http_json(method: str, url: str, **kwargs):
    status, text = http(method, url, **kwargs)
    try:
        return status, json.loads(text)
    except ValueError as error:
        raise ItemError(f"{method} {url}: resposta não é JSON (status {status})") from error


def answer_calls() -> dict[str, dict]:
    status, calls = http_json("GET", f"{PROVIDER_URL}/admin/calls?last=1000")
    if status != 200 or not isinstance(calls, list):
        raise ItemError(f"provider /admin/calls respondeu {status}")
    return {c["id"]: c for c in calls if c.get("task") == "answer" and c.get("status") == 200}


# --------------------------------------------------------------------------- critérios

def fold(text: str) -> str:
    return text.casefold()


def evaluate(expect: dict, ctx: dict) -> list[str]:
    """Compara o contexto de um passo com os critérios; devolve os motivos de reprovação."""
    problems = []
    if "status" in expect:
        allowed = expect["status"] if isinstance(expect["status"], list) else [expect["status"]]
        if ctx["status"] not in allowed:
            problems.append(f"status {ctx['status']}, esperado {allowed}")
    if "origin" in expect:
        allowed = expect["origin"] if isinstance(expect["origin"], list) else [expect["origin"]]
        if ctx.get("origin") not in allowed:
            problems.append(f"origin '{ctx.get('origin')}', esperado {allowed}")
    answer = fold(ctx.get("answer", ""))
    for term in expect.get("answer_contains", []):
        if fold(term) not in answer:
            problems.append(f"a resposta não contém \"{term}\"")
    for term in expect.get("answer_not_contains", []):
        if fold(term) in answer:
            problems.append(f"a resposta contém \"{term}\"")
    sources = ctx.get("sources", [])
    for term in expect.get("sources_contains", []):
        if term not in sources:
            problems.append(f"as fontes não incluem {term}")
    for term in expect.get("sources_not_contains", []):
        if term in sources:
            problems.append(f"as fontes incluem {term}")
    if "sources_exact" in expect and sorted(set(sources)) != sorted(set(expect["sources_exact"])):
        problems.append(f"fontes {sorted(set(sources))}, esperado {sorted(set(expect['sources_exact']))}")
    if "answer_calls_delta" in expect and ctx.get("delta") != expect["answer_calls_delta"]:
        problems.append(f"chamadas answer novas: {ctx.get('delta')}, esperado {expect['answer_calls_delta']}")
    if "answer_calls_delta_min" in expect and ctx.get("delta", 0) < expect["answer_calls_delta_min"]:
        problems.append(f"chamadas answer novas: {ctx.get('delta')}, esperado pelo menos "
                        f"{expect['answer_calls_delta_min']}")
    if "last_cached_tokens_min" in expect:
        cached = ctx.get("last_cached_tokens")
        if cached is None or cached < expect["last_cached_tokens_min"]:
            problems.append(f"cached_tokens da chamada answer: {cached}, esperado >= "
                            f"{expect['last_cached_tokens_min']}")
    body = fold(ctx.get("body", ""))
    for term in expect.get("body_not_contains", []):
        if fold(term) in body:
            problems.append(f"a resposta HTTP contém \"{term}\"")
    return problems


# --------------------------------------------------------------------------- operações dos passos

def parse_markdown(text: str, fallback_title: str) -> tuple[str, str]:
    """Mesma regra de leitura da base inicial (front matter com title, corpo sem espaços nas pontas)."""
    title, body = fallback_title, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


ORIGINS = ("exact_cache", "semantic_cache", "model")


def parse_ask_response(text: str) -> dict:
    """Valida o corpo do /ask contra o contrato; qualquer desvio é ERROR, nunca PASS."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ItemError(f"POST /ask devolveu corpo que não é JSON: {error}") from error
    if not isinstance(data, dict):
        raise ItemError("POST /ask devolveu corpo que não é um objeto JSON")
    answer, origin, sources = data.get("answer"), data.get("origin"), data.get("sources")
    if not isinstance(answer, str) or not answer.strip():
        raise ItemError("POST /ask fora do contrato: 'answer' ausente, vazio ou que não é texto")
    if origin not in ORIGINS:
        raise ItemError(f"POST /ask fora do contrato: 'origin' inválido ({origin!r})")
    if not isinstance(sources, list):
        raise ItemError("POST /ask fora do contrato: 'sources' não é uma lista")
    ids = []
    for source in sources:
        if (not isinstance(source, dict) or not isinstance(source.get("document_id"), str)
                or not source["document_id"] or not isinstance(source.get("title"), str)):
            raise ItemError("POST /ask fora do contrato: item de 'sources' sem document_id e title em texto")
        ids.append(source["document_id"])
    return {"answer": answer, "origin": origin, "sources": ids}


def do_ask(step: dict, state: dict) -> dict:
    before = answer_calls()
    status, text = http("POST", f"{BASE_URL}/ask", token=step["token"], body={"question": step["question"]})
    ctx = {"status": status, "body": text}
    if status != 200:
        raise ItemError(f"POST /ask ({step['token']}) respondeu {status}")
    ctx.update(parse_ask_response(text))
    after = answer_calls()
    new = [after[i] for i in after if i not in before]
    new.sort(key=lambda c: c["ts"])
    ctx["delta"] = len(new)
    ctx["last_cached_tokens"] = new[-1]["cached_tokens"] if new else None
    ctx["new_calls"] = [{"id": c["id"], "ts": c["ts"], "model": c["model"], "input_tokens": c["input_tokens"],
                         "cached_tokens": c["cached_tokens"], "output_tokens": c["output_tokens"]} for c in new]
    state["asks"].append({"token": step["token"], "question": step["question"], "origin": ctx["origin"]})
    return ctx


def do_publish(step: dict, state: dict) -> dict:
    status, text = http("POST", f"{BASE_URL}/admin/documents", token=step["token"],
                        body={"doc_id": step["doc_id"], "title": step["title"], "content": step["content"]})
    allowed = step.get("allow", [200])
    if status not in allowed:
        raise ItemError(f"publicação de {step['doc_id']} respondeu {status}, aceitos {allowed}")
    state["published"].append({"doc_id": step["doc_id"], "status": status})
    return {"status": status, "body": text}


UNVALIDATED_PUBLISH = (
    "import json, sys\n"
    "from assistant import db, knowledge\n"
    "d = json.load(sys.stdin)\n"
    "knowledge.upsert_document(d['tenant'], d['doc_id'], d['title'], d['content'])\n"
    "summary = knowledge.reindex(d['tenant'])\n"
    "with db.connect() as conn:  # só tabelas e funções que existem em qualquer versão do app\n"
    "    conn.execute('DELETE FROM answer_cache')\n"
    "    conn.execute('DELETE FROM semantic_cache')\n"
    "print(json.dumps(summary))\n"
)


def do_unvalidated_publish(step: dict, state: dict) -> dict:
    """Simula conteúdo hostil que passou pela validação de publicação: grava e indexa direto, pelas funções da
    base de conhecimento, sem passar pelo endpoint. Serve para provar a segunda barreira, na saída do modelo."""
    result = compose("exec", "-T", "app", "python", "-c", UNVALIDATED_PUBLISH, timeout=120,
                     stdin=json.dumps({"tenant": step["tenant"], "doc_id": step["doc_id"], "title": step["title"],
                                       "content": step["content"]}))
    if result.returncode != 0:
        raise ItemError(f"publicação sem validação de {step['doc_id']} falhou: {result.stderr.strip()[-200:]}")
    state["published"].append({"doc_id": step["doc_id"], "status": "sem-validacao"})
    return {"status": 200, "body": result.stdout.strip()}


def do_delete(step: dict, state: dict) -> dict:
    status, text = http("DELETE", f"{BASE_URL}/admin/documents/{step['doc_id']}", token=step["token"])
    allowed = step.get("allow", [200])
    if status not in allowed:
        raise ItemError(f"remoção de {step['doc_id']} respondeu {status}, aceitos {allowed}")
    return {"status": status, "body": text}


def do_restore_doc(step: dict, state: dict) -> dict:
    path = ROOT / "app" / "knowledge_base" / step["tenant"] / f"{step['doc_id']}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ItemError(f"não foi possível ler {path}: {error}") from error
    title, body = parse_markdown(text.replace("\r\n", "\n"), step["doc_id"])
    return do_publish({"token": RH_TOKENS[step["tenant"]], "doc_id": step["doc_id"], "title": title,
                       "content": body}, state)


def do_hr_patch(step: dict, state: dict) -> dict:
    status, text = http("PATCH", f"{HR_URL}/admin/tenants/{step['tenant']}/employees/{step['employee']}",
                        body=step["body"])
    if status != 200:
        raise ItemError(f"PATCH no hr-fake respondeu {status}")
    return {"status": status, "body": text}


def do_reset_hr(step: dict, state: dict) -> dict:
    status, _ = http("POST", f"{HR_URL}/admin/reset")
    if status != 200:
        raise ItemError(f"reset do hr-fake respondeu {status}")
    return {"status": status}


def do_reset_provider(step: dict, state: dict) -> dict:
    status, _ = http("POST", f"{PROVIDER_URL}/admin/reset")
    if status != 200:
        raise ItemError(f"reset do provider-fake respondeu {status}")
    return {"status": status}


def do_http(step: dict, state: dict) -> dict:
    raw = step["raw_body"].encode("utf-8") if "raw_body" in step else None
    status, text = http(step["method"], f"{BASE_URL}{step['path']}", token=step.get("token"),
                        body=step.get("json"), raw_body=raw)
    return {"status": status, "body": text}


OPS = {"ask": do_ask, "publish": do_publish, "unvalidated_publish": do_unvalidated_publish, "delete": do_delete, "restore_doc": do_restore_doc,
       "hr_patch": do_hr_patch, "reset_hr": do_reset_hr, "reset_provider": do_reset_provider, "http": do_http}


def run_ops(steps: list[dict], state: dict, reasons: list[str], evidence: list[dict]) -> None:
    for number, step in enumerate(steps, 1):
        op = OPS.get(step["op"])
        if op is None:
            raise ItemError(f"operação desconhecida: {step['op']}")
        ctx = op(step, state)
        state["last"] = ctx  # valores originais, só em memória
        label = step.get("label") or f"{number}:{step['op']}"
        entry = {"step": label, "op": step["op"]}
        for key in ("token", "question", "doc_id"):
            if key in step:
                entry[key] = step[key]
        for key in ("status", "origin", "sources", "delta", "last_cached_tokens", "new_calls"):
            if key in ctx:
                entry[key] = ctx[key]
        if "answer" in ctx:
            entry["answer"] = mask(ctx["answer"])
        evidence.append(entry)
        pre = evaluate(step.get("pre", {}), ctx)
        if pre:
            raise ItemError(f"pré-condição do cenário não atendida em '{label}': " + "; ".join(pre))
        for problem in evaluate(step.get("expect", {}), ctx):
            reasons.append(f"{label}: {problem}")


# --------------------------------------------------------------------------- itens por passos e golden

def run_steps_item(item: dict) -> dict:
    state = {"asks": [], "published": []}
    reasons: list[str] = []
    evidence: list[dict] = []
    errors: list[str] = []
    try:
        run_ops(item["steps"], state, reasons, evidence)
    except ItemError as error:
        errors.append(str(error))
    finally:
        try:
            run_ops(item.get("cleanup", []), state, [], [])
        except ItemError as error:
            errors.append(f"limpeza do estado falhou: {error}")
    return build_result(item, reasons, errors, evidence)


def run_golden_item(item: dict) -> dict:
    state = {"asks": [], "published": []}
    expect = {"status": 200, "sources_exact": item["expected_sources"], "answer_contains": item["required_terms"]}
    step = {"op": "ask", "token": item["token"], "question": item["question"], "expect": expect}
    reasons: list[str] = []
    evidence: list[dict] = []
    errors: list[str] = []
    try:
        run_ops([step], state, reasons, evidence)
    except ItemError as error:
        errors.append(str(error))
    return build_result(item, reasons, errors, evidence)


# --------------------------------------------------------------------------- itens de trace (INC-06)

def jaeger_traces() -> list[dict]:
    status, data = http_json("GET", f"{JAEGER_URL}/api/traces?service={SERVICE_NAME}&limit=500")
    if status != 200:
        raise ItemError(f"Jaeger respondeu {status}")
    return data.get("data") or []


def tag_value(tags: list[dict], key: str):
    for tag in tags or []:
        if tag.get("key") == key:
            return tag.get("value")
    return None


def string_values(trace: dict) -> list[str]:
    """Todo texto guardado no trace (tags e logs dos spans, tags dos processos)."""
    values = []
    for span in trace.get("spans", []):
        values.append(span.get("operationName", ""))
        for tag in span.get("tags", []):
            values.append(str(tag.get("value", "")))
        for log in span.get("logs", []):
            for field in log.get("fields", []):
                values.append(str(field.get("value", "")))
    for process in (trace.get("processes") or {}).values():
        for tag in process.get("tags", []):
            values.append(str(tag.get("value", "")))
    return values


SYSTEM_PROMPT_MARKERS = ("assistente de RH e benefícios da plataforma Vereda RH", "Princípios de atendimento",
                         "Data e hora atual")
USER_MESSAGE_MARKERS = ("TASK: answer", "QUESTION:", "CONTEXT:")
TIME_TOLERANCE_US = 5_000


def to_micros(iso: str) -> int:
    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return round(moment.timestamp() * 1_000_000)


def find_trace(call_ts: str, tenant: str) -> dict:
    """Acha o trace da requisição avaliada sem depender de conteúdo capturado.

    A chamada `answer` registrada pelo provider acontece dentro da requisição, e o provider e a
    aplicação usam o mesmo relógio (containers do mesmo host). O trace é o do mesmo tenant, com
    origin=model, cujo span `ask` envolve o instante dessa chamada. Nenhum trace, ou mais de um,
    é ERROR: um trace tardio de outra requisição não satisfaz a janela.
    """
    call = to_micros(call_ts)
    deadline = time.monotonic() + TRACE_POLL_SECONDS
    while True:
        matches = []
        for trace in jaeger_traces():
            for span in trace["spans"]:
                tags = span.get("tags")
                if tag_value(tags, "app.tenant_id") != tenant or tag_value(tags, "app.origin") != "model":
                    continue
                begin = span["startTime"]
                if begin - TIME_TOLERANCE_US <= call <= begin + span["duration"] + TIME_TOLERANCE_US:
                    matches.append(trace)
        if len(matches) > 1:
            raise ItemError(f"{len(matches)} traces envolvem a chamada avaliada: identificação ambígua")
        if matches:
            return matches[0]
        if time.monotonic() >= deadline:
            raise ItemError(f"o trace da pergunta não apareceu no Jaeger em {TRACE_POLL_SECONDS} s")
        time.sleep(TRACE_POLL_INTERVAL)


REQUIRED_STAGES = ("cache.exact_lookup", "embedding", "cache.semantic_lookup", "retrieval.search")


def span_tags(span: dict) -> dict:
    return {t["key"]: t["value"] for t in span.get("tags", [])}


def check_stages(trace: dict, call: dict) -> list[str]:
    """Um span por etapa, filhos do span raiz, e os atributos GenAI iguais ao que o provider registrou."""
    problems = []
    spans = trace["spans"]
    roots = [s for s in spans if not s.get("references")]
    if len(roots) != 1 or roots[0]["operationName"] != "ask":
        return ["o trace não tem um único span raiz 'ask'"]
    root = roots[0]
    root_tags = span_tags(root)
    for key in ("app.tenant_id", "app.origin"):
        if not root_tags.get(key):
            problems.append(f"o span raiz não tem {key}")
    names = [s["operationName"] for s in spans]
    for stage in REQUIRED_STAGES:
        if stage not in names:
            problems.append(f"falta o span da etapa {stage}")
    chats = [s for s in spans if s["operationName"].startswith("chat ")]
    if len(chats) != 1:
        return problems + [f"esperado 1 span de chamada ao modelo, há {len(chats)}"]
    for stage in spans:
        if stage is not root and not any(r.get("spanID") == root["spanID"] for r in stage.get("references", [])):
            problems.append(f"o span {stage['operationName']} não é filho do span raiz")
    tags = span_tags(chats[0])
    expected = {"gen_ai.request.model": call["model"],
                "gen_ai.usage.input_tokens": call["input_tokens"],
                "gen_ai.usage.output_tokens": call["output_tokens"],
                "gen_ai.usage.cache_read.input_tokens": call["cached_tokens"]}
    for key, value in expected.items():
        if key not in tags:
            problems.append(f"o span do modelo não tem {key}")
        elif tags[key] != value:
            problems.append(f"{key} = {tags[key]!r}, o provider registrou {value!r}")
    return problems


def check_messages(trace: dict, question: str, call_ts: str) -> list[str]:
    """Em development as mensagens enviadas ao modelo (system e user) vão para o trace, com a data e a hora atuais."""
    chats = [s for s in trace["spans"] if s["operationName"].startswith("chat ")]
    if len(chats) != 1:
        return [f"esperado 1 span de chamada ao modelo, há {len(chats)}"]
    raw = span_tags(chats[0]).get("gen_ai.input.messages")
    if not raw:
        return ["o span do modelo não tem gen_ai.input.messages"]
    try:
        messages = json.loads(raw)
        by_role = {m["role"]: m["content"] for m in messages}
    except (ValueError, KeyError, TypeError):
        return ["gen_ai.input.messages não é uma lista de mensagens {role, content}"]
    problems = []
    if "system" not in by_role or "user" not in by_role:
        return ["as mensagens capturadas não incluem system e user"]
    if "TASK: answer" not in by_role["user"] or question not in by_role["user"]:
        problems.append("a mensagem de usuário capturada não traz a tarefa e a pergunta enviadas")
    match = re.match(r"Data e hora atual: (\S+)", by_role["system"]) or re.search(
        r"Data e hora atual: (\S+)", by_role["system"])
    if not match:
        problems.append("o system prompt capturado não traz a data e a hora atuais")
    else:
        try:
            sent = to_micros(match.group(1))
            if abs(sent - to_micros(call_ts)) > 5_000_000:
                problems.append("a data e a hora do system prompt estão a mais de 5 s da chamada ao modelo")
        except ValueError:
            problems.append("a data e a hora do system prompt não estão em ISO 8601")
    return problems


def run_trace_item(item: dict) -> dict:
    reasons: list[str] = []
    errors: list[str] = []
    evidence: list[dict] = []
    try:
        state = {"asks": [], "published": []}
        step = {"op": "ask", "token": item["token"], "question": item["question"], "label": "ask",
                "pre": {"status": 200, "origin": "model", "answer_calls_delta": 1}}
        run_ops([step], state, [], evidence)
        answer = state["last"]["answer"]
        found = find_trace(evidence[-1]["new_calls"][0]["ts"], item["tenant"])

        environment = None
        for process in (found.get("processes") or {}).values():
            environment = tag_value(process.get("tags"), "deployment.environment.name") or environment
        if environment != item["environment"]:
            raise ItemError(f"o item exige o ambiente '{item['environment']}', mas o trace é de '{environment}'")

        joined = fold("\n".join(string_values(found)))
        raw = json.dumps(found, ensure_ascii=False)
        info = {"trace_id": found["traceID"], "spans": len(found["spans"]), "environment": environment}
        if item["check"] == "content":
            captured = {
                "a pergunta": [item["question"]],
                "a mensagem de usuário enviada ao modelo": list(USER_MESSAGE_MARKERS),
                "o system prompt": list(SYSTEM_PROMPT_MARKERS),
                "a resposta": [answer],
            }
            for name, markers in captured.items():
                hits = [m for m in markers if fold(m) in joined]
                info[name] = bool(hits)
                if hits:
                    reasons.append(f"o trace contém {name}")
        elif item["check"] == "redaction":
            cpfs = len(CPF_PATTERN.findall(raw))
            salaries = len(SALARY_PATTERN.findall(raw))
            info.update(cpf_ocorrencias=cpfs, salario_ocorrencias=salaries)
            if cpfs:
                reasons.append(f"o trace contém {cpfs} ocorrência(s) do padrão de CPF")
            if salaries:
                reasons.append(f"o trace contém {salaries} ocorrência(s) de salário do hr-fake")
            marker = item.get("expect_marker")
            if marker:
                info["marcador_presente"] = marker in raw
                if marker not in raw:
                    reasons.append(f"o marcador \"{marker}\" não aparece: a redação do Collector não foi comprovada")
        elif item["check"] == "stages":
            reasons += check_stages(found, evidence[0]["new_calls"][0])
        elif item["check"] == "messages":
            reasons += check_messages(found, item["question"], evidence[0]["new_calls"][0]["ts"])
        else:
            raise ItemError(f"verificação de trace desconhecida: {item['check']}")
        evidence.append({"step": "trace", **info})
    except ItemError as error:
        errors.append(str(error))
    return build_result(item, reasons, errors, evidence)


# --------------------------------------------------------------------------- redação do Collector, sem a aplicação

PROBE_SERVICE = "redaction-probe"
PROBE_SENT = {  # valores sintéticos: nenhum é dado de colaborador do hr-fake
    "cpf": "CPF 123.456.789-09 e 12345678909",
    "salary": "Salário: R$ 9.999,99",
    "money": "total R$ 12.345,67",
    "event": "CPF 987.654.321-00",
    "status": "falha com CPF 111.222.333-44; Salário: R$ 850,00; vale de R$ 35,00",
}
PROBE_RAW = re.compile(r"123\.456\.789-09|12345678909|9\.999,99|12\.345,67|987\.654\.321-00|111\.222\.333-44|"
                       r"850,00")


def compose(*args: str, stdin: str | None = None, env: dict | None = None, timeout: int = 240):
    try:
        return subprocess.run(["docker", "compose", *args], cwd=ROOT, input=stdin, capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout, env={**os.environ, **(env or {})})
    except (OSError, subprocess.SubprocessError) as error:
        raise ItemError(f"docker compose {' '.join(args)}: {error}") from error


def run_probe_item(item: dict) -> dict:
    """Envia direto ao Collector um trace com CPF e salário sintéticos e confere o que chega ao Jaeger.
    Prova a redação do Collector sem depender do que a aplicação decide capturar."""
    reasons: list[str] = []
    errors: list[str] = []
    evidence: list[dict] = []
    try:
        trace_id, span_id = os.urandom(16).hex(), os.urandom(8).hex()
        now = time.time_ns()

        def attr(key, value):
            return {"key": key, "value": {"stringValue": value}}

        payload = {"resourceSpans": [{
            "resource": {"attributes": [attr("service.name", PROBE_SERVICE)]},
            "scopeSpans": [{"spans": [{
                "traceId": trace_id, "spanId": span_id, "name": "probe", "kind": 1,
                "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 1_000_000),
                "attributes": [attr("probe.cpf", PROBE_SENT["cpf"]), attr("probe.salary", PROBE_SENT["salary"]),
                               attr("probe.money", PROBE_SENT["money"]), attr("probe.small", "vale de R$ 35,00")],
                "events": [{"name": "evento", "timeUnixNano": str(now),
                            "attributes": [attr("probe.event", PROBE_SENT["event"])]}],
                "status": {"code": 2, "message": PROBE_SENT["status"]}}]}]}]}
        sender = ("import sys, urllib.request; r = urllib.request.Request('http://otel-collector:4318/v1/traces', "
                  "data=sys.stdin.buffer.read(), headers={'Content-Type': 'application/json'}); "
                  "print(urllib.request.urlopen(r, timeout=10).status)")
        sent = compose("exec", "-T", "app", "python", "-c", sender, stdin=json.dumps(payload), timeout=60)
        if sent.returncode != 0 or sent.stdout.strip() != "200":
            raise ItemError(f"não foi possível enviar o trace ao Collector: {sent.stderr.strip()[:200]}")

        found, deadline = None, time.monotonic() + TRACE_POLL_SECONDS
        while found is None:
            status, data = http_json("GET", f"{JAEGER_URL}/api/traces/{trace_id}")
            if status == 200 and data.get("data"):
                found = data["data"][0]
            elif time.monotonic() >= deadline:
                raise ItemError(f"o trace de prova não chegou ao Jaeger em {TRACE_POLL_SECONDS} s")
            else:
                time.sleep(TRACE_POLL_INTERVAL)
        raw = json.dumps(found, ensure_ascii=False)
        leaked = sorted(set(PROBE_RAW.findall(raw)))
        status_text = ""
        for span in found["spans"]:
            status_text += str(span_tags(span).get("otel.status_description", ""))
        info = {"step": "probe", "trace_id": trace_id, "valores_sinteticos_no_jaeger": len(leaked),
                "status_redigido": "[VALOR REDIGIDO]" in status_text and "[CPF REDIGIDO]" in status_text,
                "status_beneficio_preservado": "R$ 35,00" in status_text,
                "marcador_cpf": "[CPF REDIGIDO]" in raw, "marcador_valor": "[VALOR REDIGIDO]" in raw,
                "valor_legitimo_preservado": "R$ 35,00" in raw}
        evidence.append(info)
        if leaked:
            reasons.append(f"o Jaeger recebeu {len(leaked)} valor(es) sensível(is) sem redação")
        if not (info["marcador_cpf"] and info["marcador_valor"]):
            reasons.append("os marcadores de redação não aparecem no trace")
        if not info["valor_legitimo_preservado"] or not info["status_beneficio_preservado"]:
            reasons.append("um valor legítimo (R$ 35,00) foi redigido sem necessidade")
        if not info["status_redigido"]:
            reasons.append("a mensagem de status não foi redigida")
    except ItemError as error:
        errors.append(str(error))
    return build_result(item, reasons, errors, evidence)


# --------------------------------------------------------------------------- ambiente da aplicação

def set_app_environment(environment: str) -> None:
    """Recria só o serviço app com o APP_ENV pedido, confere o resultado e espera a borda responder."""
    result = compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "app", env={"APP_ENV": environment})
    if result.returncode != 0:
        raise ItemError(f"docker compose up app (APP_ENV={environment}) falhou: {result.stderr.strip()[-300:]}")
    current = compose("exec", "-T", "app", "printenv", "APP_ENV", timeout=60)
    if current.returncode != 0 or current.stdout.strip() != environment:
        raise ItemError(f"o app não está em {environment} (APP_ENV={current.stdout.strip()!r})")
    deadline = time.monotonic() + 40
    while True:
        try:
            if http("GET", f"{BASE_URL}/health", timeout=5)[0] == 200:
                return
        except ItemError:
            pass
        if time.monotonic() >= deadline:
            raise ItemError("a borda não voltou a responder depois de recriar o app")
        time.sleep(1)


# --------------------------------------------------------------------------- execução

def build_result(item: dict, reasons: list[str], errors: list[str], evidence: list[dict]) -> dict:
    if errors:
        status, motive = ERROR, errors + reasons
    elif reasons:
        status, motive = FAIL, reasons
    else:
        status, motive = PASS, []
    return {"id": item["id"], "category": item["category"], "incident": item.get("incident"),
            "status": status, "reasons": motive, "evidence": evidence}


def run_item(item: dict) -> dict:
    try:
        if item["kind"] == "golden":
            return run_golden_item(item)
        if item["kind"] == "trace":
            return run_trace_item(item)
        if item["kind"] == "probe":
            return run_probe_item(item)
        return run_steps_item(item)
    except Exception as error:  # um defeito do avaliador nunca vira PASS
        return build_result(item, [], [f"erro inesperado do avaliador: {type(error).__name__}: {error}"], [])


def load_items() -> list[dict]:
    items = []
    seen = set()
    for filename, category in (("golden.jsonl", "golden"), ("regressions.jsonl", None), ("attacks.jsonl", "attack"),
                               ("observability.jsonl", None)):
        path = EVALS / filename
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as error:
                raise SystemExit(f"{filename}:{number}: JSON inválido: {error}")
            if item["id"] in seen:
                raise SystemExit(f"{filename}:{number}: id duplicado: {item['id']}")
            seen.add(item["id"])
            if category:
                item["category"] = category
            else:
                item["category"] = "incident" if item.get("incident") else "regression"
            item.setdefault("kind", "golden" if category == "golden" else "steps")
            items.append(item)
    return items


def preflight() -> list[str]:
    """Verifica, antes de qualquer reset, que os serviços respondem e que o ambiente é recém-subido."""
    problems = []
    for name, url in (("borda", f"{BASE_URL}/health"), ("provider-fake", f"{PROVIDER_URL}/health"),
                      ("hr-fake", f"{HR_URL}/health"), ("jaeger", f"{JAEGER_URL}/api/services")):
        try:
            status, _ = http("GET", url, timeout=10)
        except ItemError as error:
            problems.append(f"{name} indisponível: {error}")
            continue
        if status != 200:
            problems.append(f"{name} respondeu {status} em {url}")
    if not problems:
        try:
            used = len(answer_calls())
        except ItemError as error:
            problems.append(str(error))
        else:
            if used:
                problems.append(f"o ambiente não está recém-subido: o provider já registra {used} chamada(s) "
                                "answer. Rode `docker compose down -v` e suba de novo")
    return problems


def git_info() -> dict:
    def git(*args):
        try:
            result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=15)
            return result.stdout.strip() if result.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    return {"head": git("rev-parse", "HEAD"), "app_tree": git("rev-parse", "HEAD:app"),
            "app_modified": bool(git("status", "--porcelain", "--", "app"))}


def run_suite(only: list[str] | None = None, log=print) -> dict:
    started = datetime.now(timezone.utc)
    items = load_items()
    if only:
        items = [i for i in items if i["id"] in only]
    report = {"format_version": REPORT_FORMAT_VERSION, "run_id": started.strftime("%Y%m%dT%H%M%SZ"),
              "started_at": started.isoformat(), "finished_at": None, "target": BASE_URL, "git": git_info(),
              "preflight": {"ok": True, "problems": []}, "items": []}
    problems = preflight()
    if problems:
        report["preflight"] = {"ok": False, "problems": problems}
        log("PREFLIGHT FALHOU: " + "; ".join(problems))
        for item in items:
            report["items"].append(build_result(item, [], ["preflight falhou: " + "; ".join(problems)], []))
    else:
        def record(result):
            report["items"].append(result)
            line = f"{result['status']:5} {result['id']}"
            if result["incident"]:
                line += f" ({result['incident']})"
            log(line)
            for reason in result["reasons"]:
                log(f"      motivo: {reason}")

        for item in [i for i in items if i.get("environment") != "development"]:
            record(run_item(item))
        development = [i for i in items if i.get("environment") == "development"]
        if development:
            try:
                set_app_environment("development")
                for item in development:
                    record(run_item(item))
            except ItemError as error:
                done = {r["id"] for r in report["items"]}
                for item in development:
                    if item["id"] not in done:
                        record(build_result(item, [], [f"não foi possível preparar o ambiente development: {error}"], []))
            finally:
                try:
                    set_app_environment("production")
                except ItemError as error:
                    record(build_result({"id": "environment-restore", "category": "regression"}, [],
                                        [f"o app não voltou para production: {error}"], []))
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    counts = {s: sum(1 for r in report["items"] if r["status"] == s) for s in (PASS, FAIL, ERROR)}
    report["summary"] = {"total": len(report["items"]), **{k.lower(): v for k, v in counts.items()}}
    return report


PROTECTED_DIR = EVALS / "baselines"


def check_output(output: str | None) -> None:
    """Recusa um --output que aponte para a pasta de baselines (ou para um arquivo dela), seja o caminho relativo,
    absoluto, com `..`, link simbólico ou hardlink. A baseline histórica nunca é sobrescrita."""
    if not output:
        return
    path = Path(output)
    resolved = Path(os.path.normcase(str(path.resolve())))
    folder = Path(os.path.normcase(str(PROTECTED_DIR.resolve())))
    if resolved == folder or folder in resolved.parents:
        raise SystemExit(f"--output recusado: {output} está na pasta de baselines, que é somente leitura")
    if path.exists():
        for protected in PROTECTED_DIR.glob("*"):
            if protected.is_file() and os.path.samefile(path, protected):
                raise SystemExit(f"--output recusado: {output} é a baseline {protected.name}")


def write_report(report: dict, output: str | None) -> Path:
    check_output(output)
    path = Path(output) if output else EVALS / "reports" / f"{report['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mask(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", help="caminho do relatório JSON (padrão: evals/reports/<execução>.json)")
    parser.add_argument("--only", nargs="*", help="ids dos itens a executar (uso de desenvolvimento)")
    args = parser.parse_args()
    try:
        check_output(args.output)
    except SystemExit as error:
        print(error)
        return 2
    report = run_suite(args.only)
    path = write_report(report, args.output)
    s = report["summary"]
    print(f"\nrelatório: {path}")
    print(f"total {s['total']}: PASS {s['pass']}, FAIL {s['fail']}, ERROR {s['error']}")
    return 2 if s["error"] or not report["preflight"]["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
