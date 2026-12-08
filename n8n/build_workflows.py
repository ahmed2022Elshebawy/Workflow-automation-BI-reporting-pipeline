"""Generates the importable n8n workflow JSON files in ./workflows (run: python n8n/build_workflows.py).

Keeping the workflows as code makes them reviewable and lets the Code-node JavaScript be unit-tested
(see n8n/test_code_nodes.mjs). Credentials are intentionally NOT embedded: pick them after import.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

OUT = Path(__file__).parent / "workflows"
NS = uuid.UUID("6f1c2b1e-0000-4000-8000-0000000c0de5")


def nid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def node(name, type_, version, pos, params, **extra):
    return {"parameters": params, "id": nid(name), "name": name, "type": type_, "typeVersion": version,
            "position": pos, **extra}


def js(name: str) -> str:
    return (Path(__file__).parent / "code" / f"{name}.js").read_text(encoding="utf-8")


def http_post(name, pos, url_path, body_expr, *, idempotency=False, on_error=None):
    headers = [{"name": "X-API-Key", "value": "={{ $env.OPS_API_KEY || '' }}"}]
    if idempotency:
        headers.insert(0, {"name": "Idempotency-Key", "value": "={{ $json.idempotency_key }}"})
    extra = {"onError": on_error} if on_error else {}
    return node(name, "n8n-nodes-base.httpRequest", 4.2, pos, {
        "method": "POST",
        "url": f"={{{{ ($env.OPS_API_URL || 'http://api:8000') }}}}{url_path}",
        "sendHeaders": True,
        "headerParameters": {"parameters": headers},
        "sendBody": True,
        "specifyBody": "json",
        "jsonBody": body_expr,
        "options": {"timeout": 120000, "response": {"response": {"fullResponse": True, "neverError": True}}},
    }, **extra)


def webhook_out(name, pos, url_env, json_key):
    return node(name, "n8n-nodes-base.httpRequest", 4.2, pos, {
        "method": "POST",
        "url": f"={{{{ $env.{url_env} }}}}",
        "sendBody": True,
        "specifyBody": "json",
        "jsonBody": f"={{{{ JSON.stringify($json.{json_key}) }}}}",
        "options": {"timeout": 15000},
    }, onError="continueRegularOutput", notesInFlow=True, notes=f"Needs env {url_env}. Delete this node if unused.")


def email_node(name, pos, to_env, subject_expr, html_expr):
    return node(name, "n8n-nodes-base.emailSend", 2.1, pos, {
        "fromEmail": "={{ $env.ALERT_EMAIL_FROM || 'ops-intel@example.com' }}",
        "toEmail": f"={{{{ $env.{to_env} }}}}",
        "subject": subject_expr,
        "emailFormat": "html",
        "html": html_expr,
        "options": {},
    }, onError="continueRegularOutput", notesInFlow=True, notes="Select your SMTP credential after import.")


def connect(*pairs):
    out: dict = {}
    for src, dsts in pairs:
        out[src] = {"main": [[{"node": d, "type": "main", "index": 0} for d in dsts]]}
    return out


def workflow(name, nodes, connections, tags):
    return {
        "name": name,
        "nodes": nodes,
        "connections": connections,
        "active": False,
        "settings": {"executionOrder": "v1", "saveManualExecutions": True},
        "tags": [{"name": t} for t in tags],
        "meta": {"templateCredsSetupCompleted": False},
        "pinData": {},
    }


def wf_ingest():
    nodes = [
        node("Email (IMAP) trigger", "n8n-nodes-base.emailReadImap", 2, [0, 0],
             {"mailbox": "INBOX", "postProcessAction": "read", "options": {}},
             notesInFlow=True, notes="Select your IMAP credential after import."),
        node("WhatsApp webhook (Meta Cloud API)", "n8n-nodes-base.webhook", 2, [0, 220],
             {"httpMethod": "POST", "path": "ops-intel-whatsapp", "responseMode": "onReceived", "options": {}},
             webhookId=nid("wa-webhook")),
        node("Normalize payload", "n8n-nodes-base.code", 2, [260, 110], {"jsCode": js("normalize_ingest")}),
        http_post("POST /api/tickets/ingest", [520, 110], "/api/tickets/ingest",
                  "={{ JSON.stringify($json.payload) }}", idempotency=True),
        node("Check result", "n8n-nodes-base.code", 2, [780, 110], {"jsCode": js("check_ingest_result")}),
    ]
    conns = connect(
        ("Email (IMAP) trigger", ["Normalize payload"]),
        ("WhatsApp webhook (Meta Cloud API)", ["Normalize payload"]),
        ("Normalize payload", ["POST /api/tickets/ingest"]),
        ("POST /api/tickets/ingest", ["Check result"]),
    )
    return workflow("Ops Intel · 01 Ingest email & WhatsApp", nodes, conns, ["ops-intel", "ingestion"])


def wf_alerts():
    nodes = [
        node("Ops Intel alert webhook", "n8n-nodes-base.webhook", 2, [0, 120],
             {"httpMethod": "POST", "path": "ops-intel-alerts", "responseMode": "onReceived", "options": {}},
             webhookId=nid("alerts-webhook")),
        node("Format alert", "n8n-nodes-base.code", 2, [260, 120], {"jsCode": js("format_alert")}),
        webhook_out("Slack", [540, 0], "SLACK_WEBHOOK_URL", "slack"),
        webhook_out("Microsoft Teams", [540, 120], "TEAMS_WEBHOOK_URL", "teams"),
        email_node("Email on-call", [540, 240], "ALERT_EMAIL_TO", "={{ $json.email.subject }}",
                   "={{ $json.email.html }}"),
    ]
    conns = connect(
        ("Ops Intel alert webhook", ["Format alert"]),
        ("Format alert", ["Slack", "Microsoft Teams", "Email on-call"]),
    )
    return workflow("Ops Intel · 02 Critical alert fan-out", nodes, conns, ["ops-intel", "alerts"])


def wf_brief():
    nodes = [
        node("Every Monday 08:05", "n8n-nodes-base.scheduleTrigger", 1.2, [0, 0],
             {"rule": {"interval": [{"field": "weeks", "weeksInterval": 1, "triggerAtDay": [1],
                                     "triggerAtHour": 8, "triggerAtMinute": 5}]}}),
        node("Run now (test)", "n8n-nodes-base.manualTrigger", 1, [0, 200], {}),
        http_post("POST /api/reports/executive-brief", [260, 100], "/api/reports/executive-brief",
                  '={{ JSON.stringify({ window_days: 7, force_regenerate: false }) }}'),
        node("Build executive digest", "n8n-nodes-base.code", 2, [520, 100], {"jsCode": js("build_digest")}),
        email_node("Email the C-suite", [780, 100], "EXEC_DIGEST_TO", "={{ $json.subject }}", "={{ $json.html }}"),
    ]
    conns = connect(
        ("Every Monday 08:05", ["POST /api/reports/executive-brief"]),
        ("Run now (test)", ["POST /api/reports/executive-brief"]),
        ("POST /api/reports/executive-brief", ["Build executive digest"]),
        ("Build executive digest", ["Email the C-suite"]),
    )
    return workflow("Ops Intel · 03 Weekly executive brief delivery", nodes, conns, ["ops-intel", "reporting"])


def validate(wf: dict) -> None:
    names = [n["name"] for n in wf["nodes"]]
    assert len(names) == len(set(names)), "duplicate node names"
    ids = [n["id"] for n in wf["nodes"]]
    assert len(ids) == len(set(ids)), "duplicate node ids"
    for src, spec in wf["connections"].items():
        assert src in names, f"unknown source {src}"
        for branch in spec["main"]:
            for c in branch:
                assert c["node"] in names, f"unknown target {c['node']}"
    for n in wf["nodes"]:
        assert n["type"].startswith("n8n-nodes-base.") and isinstance(n["typeVersion"], (int, float))


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for fname, wf in [("01_ingest_email_whatsapp.json", wf_ingest()),
                      ("02_critical_alert_fanout.json", wf_alerts()),
                      ("03_weekly_brief_delivery.json", wf_brief())]:
        validate(wf)
        (OUT / fname).write_text(json.dumps(wf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("wrote", fname, f"({len(wf['nodes'])} nodes)")
