"""Gate de qualidade pareado: roda a suíte inteira e compara o resultado, por ID, com a baseline histórica.

    Windows: py -3.12 evals/gate.py          Linux: python3 evals/gate.py

Reutiliza evals/run.py (mesmos itens, mesmo ambiente). Não altera a baseline, não sobe nem derruba serviços e
não tem média, tolerância nem exceção: o gate só aprova quando todos os itens esperados existem e estão em PASS.

Códigos de saída:
  0  aprovado
  1  reprovado por resultado: algum item em FAIL (regressão contra a baseline, incidente ou ataque,
     item novo ou golden não aprovado)
  2  reprovado por erro de avaliação ou integridade: item em ERROR (inclui app parado ou indisponível),
     item esperado ausente, item inesperado, ID duplicado, relatório inválido ou falha ao executar a suíte

O relatório da execução é gravado antes da comparação e fica preservado mesmo quando o gate reprova.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run  # noqa: E402

BASELINE = run.EVALS / "baselines" / "v1-baseline.json"
STATUSES = (run.PASS, run.FAIL, run.ERROR)
EXIT_APPROVED, EXIT_FAILED, EXIT_INTEGRITY = 0, 1, 2


def validate_report(report, name: str) -> list[str]:
    """Problemas de formato ou de consistência do relatório. Vazio quando o relatório é utilizável."""
    if not isinstance(report, dict):
        return [f"{name}: o relatório não é um objeto JSON"]
    problems = []
    if report.get("format_version") != run.REPORT_FORMAT_VERSION:
        problems.append(f"{name}: format_version {report.get('format_version')!r}, esperado "
                        f"{run.REPORT_FORMAT_VERSION}")
    items = report.get("items")
    if not isinstance(items, list) or not items:
        return problems + [f"{name}: sem lista de itens"]
    seen, duplicated = set(), set()
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            problems.append(f"{name}: item {number} sem id válido")
            continue
        if item["id"] in seen:
            duplicated.add(item["id"])
        seen.add(item["id"])
        if item.get("status") not in STATUSES:
            problems.append(f"{name}: item {item['id']} com status inválido {item.get('status')!r}")
    for item_id in sorted(duplicated):
        problems.append(f"{name}: ID duplicado: {item_id}")
    if not isinstance(report.get("preflight"), dict) or report["preflight"].get("ok") is not True:
        problems.append(f"{name}: preflight não concluído com sucesso")
    summary = report.get("summary")
    if isinstance(summary, dict):
        counts = {s.lower(): sum(1 for i in items if isinstance(i, dict) and i.get("status") == s) for s in STATUSES}
        for key, value in {"total": len(items), **counts}.items():
            if summary.get(key) != value:
                problems.append(f"{name}: summary.{key}={summary.get(key)!r} não confere com os itens ({value})")
    else:
        problems.append(f"{name}: sem summary")
    return problems


def compare(report: dict, baseline: dict, expected_ids: set[str]) -> dict:
    """Compara o relatório atual com a baseline, por ID. Devolve {"exit": código, "rows": [...], "integrity": [...]}.

    Cada linha reprovada traz id, incidente, estado na baseline (PASS, FAIL ou NEW), estado atual e motivo."""
    integrity = validate_report(baseline, "baseline") + validate_report(report, "relatório")
    rows: list[dict] = []
    if integrity and not isinstance(report, dict):
        return {"exit": EXIT_INTEGRITY, "rows": rows, "integrity": integrity}
    if any(p.startswith("relatório: sem lista de itens") for p in integrity) or not isinstance(baseline, dict) \
            or not isinstance(baseline.get("items"), list):
        return {"exit": EXIT_INTEGRITY, "rows": rows, "integrity": integrity}

    before = {i["id"]: i for i in baseline["items"] if isinstance(i, dict) and isinstance(i.get("id"), str)}
    now = {}
    for item in report["items"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            now.setdefault(item["id"], item)
    expected = set(expected_ids) | set(before)

    for item_id in sorted(expected - set(now)):
        integrity.append(f"item esperado ausente do relatório: {item_id}")
    for item_id in sorted(set(now) - expected):
        integrity.append(f"item inesperado no relatório: {item_id}")

    functional = False
    has_error = False
    for item_id, item in now.items():
        status = item.get("status")
        if status == run.PASS:
            continue
        known = before.get(item_id)
        baseline_state = known["status"] if known and known.get("status") in STATUSES else "NEW"
        category = item.get("category")
        why = []
        if status == run.ERROR:
            has_error = True
            why.append("erro de avaliação")
        else:
            functional = True
            if baseline_state == run.PASS:
                why.append("regressão: PASS na baseline")
            if category in ("incident", "attack") or item.get("incident"):
                why.append("incidente ou ataque reprovado")
            if baseline_state == "NEW":
                why.append("item novo não aprovado")
            if category == "golden":
                why.append("golden não aprovado")
        reasons = [str(r) for r in (item.get("reasons") or [])]
        detail = reasons[0] if reasons else "sem motivo registrado"
        rows.append({"id": item_id, "incident": item.get("incident"), "baseline": baseline_state, "current": status,
                     "reason": "; ".join(why or ["item não aprovado"]) + f" ({detail})"})

    if integrity or has_error:
        code = EXIT_INTEGRITY
    elif functional:
        code = EXIT_FAILED
    else:
        code = EXIT_APPROVED
    return {"exit": code, "rows": rows, "integrity": integrity}


def print_result(result: dict, log=print) -> None:
    for problem in result["integrity"]:
        log(f"INTEGRIDADE: {problem}")
    if result["rows"]:
        log(f"{'ID':42} {'INCIDENTE':9} {'BASELINE':8} {'ATUAL':5}  MOTIVO")
        for row in result["rows"]:
            log(f"{row['id']:42} {row['incident'] or '-':9} {row['baseline']:8} {row['current']:5}  "
                f"{run.mask(row['reason'])}")
    if result["exit"] == EXIT_APPROVED:
        log("GATE APROVADO")
    else:
        log(f"GATE REPROVADO (código de saída {result['exit']}): {len(result['rows'])} item(ns) não aprovado(s), "
            f"{len(result['integrity'])} problema(s) de integridade")


def preserve(report, output: str | None, run_id: str | None = None) -> Path:
    """Grava o relatório (mascarado) antes de qualquer comparação. Recusa --output dentro da pasta de baselines."""
    run.check_output(output)
    if not isinstance(report, dict):
        report = {"format_version": run.REPORT_FORMAT_VERSION, "items": [], "error": f"relatório não é um objeto: "
                  f"{type(report).__name__}"}
    name = run_id or str(report.get("run_id") or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    path = Path(output) if output else run.EVALS / "reports" / f"gate-{name}.json"
    return run.write_report({**report, "run_id": name}, str(path))


def reprove(message: str) -> int:
    print(f"GATE REPROVADO (código de saída {EXIT_INTEGRITY}): {message}")
    return EXIT_INTEGRITY


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", help="caminho do relatório JSON (padrão: evals/reports/gate-<execução>.json)")
    args = parser.parse_args(argv)

    try:
        run.check_output(args.output)
    except SystemExit as error:
        return reprove(str(error))

    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    try:
        expected_ids = {item["id"] for item in run.load_items()}
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    except (SystemExit, OSError, ValueError, KeyError, TypeError) as error:
        return reprove(f"datasets ou baseline inválidos: {error}")

    try:
        report = run.run_suite()
        failure = None if isinstance(report, dict) else f"a suíte devolveu {type(report).__name__}, esperado objeto"
    except (Exception, SystemExit) as error:  # a suíte quebrou: preserva o motivo e reprova
        report, failure = None, f"{type(error).__name__}: {error}"
    if failure:
        stub = {"format_version": run.REPORT_FORMAT_VERSION, "run_id": stamp, "error": failure, "items": []}
        try:
            print(f"relatório: {preserve(stub, args.output, stamp)}")
        except (OSError, SystemExit) as error:
            print(f"relatório não gravado: {error}")
        return reprove(f"a suíte não terminou: {failure}")

    try:
        path = preserve(report, args.output, stamp if not report.get("run_id") else None)
    except (OSError, SystemExit, TypeError, ValueError) as error:
        return reprove(f"não foi possível preservar o relatório: {error}")
    print(f"\nrelatório: {path}")
    summary = report.get("summary")
    if isinstance(summary, dict):
        print(f"total {summary.get('total')}: PASS {summary.get('pass')}, FAIL {summary.get('fail')}, "
              f"ERROR {summary.get('error')}\n")
    try:
        result = compare(report, baseline, expected_ids)
        print_result(result)
    except Exception as error:  # relatório malformado de um jeito não previsto: nunca vira exceção sem tratamento
        return reprove(f"relatório inválido, comparação impossível: {type(error).__name__}: {error}")
    return result["exit"]


if __name__ == "__main__":
    sys.exit(main())
