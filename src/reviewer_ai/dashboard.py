# ruff: noqa: E501
"""Local browser dashboard for starting and inspecting reviews."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

import uvicorn

from reviewer_ai.config import Settings, get_settings
from reviewer_ai.domain.models import Finding, PullRequestRef


@dataclass
class DashboardJob:
    id: str
    kind: str
    target: str
    status: str = "queued"
    phase: str = "Waiting to start"
    result: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class DashboardState:
    jobs: dict[str, DashboardJob] = field(default_factory=dict)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)


def _finding_payload(finding: Finding) -> dict[str, Any]:
    return finding.model_dump(mode="json")


def _job_payload(job: DashboardJob, *, include_result: bool = True) -> dict[str, Any]:
    payload = {
        "id": job.id,
        "kind": job.kind,
        "target": job.target,
        "status": job.status,
        "phase": job.phase,
        "error": job.error,
    }
    if include_result:
        payload["result"] = job.result
    return payload


async def _run_local(job: DashboardJob, body: dict[str, Any], settings: Settings) -> None:
    from reviewer_ai.folder import load_folder, review_folder

    folder = Path(str(body.get("folder", ""))).expanduser()
    job.phase = "Reading source snapshot"
    snapshot = load_folder(
        folder,
        max_files=int(body.get("max_files", 100)),
        max_file_chars=settings.max_syntax_file_chars,
    )
    job.phase = "Running triage and specialist reviewers"
    report = await review_folder(
        snapshot,
        settings,
        offline=bool(body.get("offline", False)),
        generate_fixes=not bool(body.get("no_fixes", False)),
    )
    job.result = report.model_dump(mode="json")


async def _run_pr(job: DashboardJob, body: dict[str, Any], settings: Settings) -> None:
    from reviewer_ai.service import review_pull_request_result

    repository = str(body.get("repository", ""))
    number = int(body.get("number", 0))
    pr = PullRequestRef.parse(repository, number)
    job.phase = "Fetching pull request and diff"
    job.phase = "Running triage and specialist reviewers"
    result = await review_pull_request_result(settings, pr)
    job.result = {
        "repository": pr.slug,
        "pull_request": pr.number,
        "findings": [_finding_payload(item) for item in result.findings],
        "changed_files": [item.model_dump(mode="json") for item in result.changed_files],
    }


async def _execute_job(job: DashboardJob, body: dict[str, Any], settings: Settings) -> None:
    job.status = "running"
    try:
        if job.kind == "local":
            await _run_local(job, body, settings)
        else:
            await _run_pr(job, body, settings)
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        job.status = "failed"
        job.phase = "Review failed"
        job.error = str(exc) or type(exc).__name__
    else:
        job.status = "completed"
        job.phase = "Review complete"


def _load_evaluation_report() -> dict[str, Any] | None:
    path = Path("eval-report.json")
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _load_webhook_reviews(database: Path) -> list[dict[str, Any]]:
    if not database.is_file():
        return []
    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            """SELECT delivery_id, repository, pr_number, status, result_json
            FROM deliveries ORDER BY received_at DESC, rowid DESC LIMIT 20"""
        ).fetchall()
    reviews = []
    for delivery_id, repository, pr_number, status, result_json in rows:
        result = None
        if result_json:
            try:
                result = json.loads(result_json)
            except json.JSONDecodeError:
                result = {"findings": [], "error": "Stored review result is invalid JSON"}
        reviews.append(
            {
                "id": f"webhook:{delivery_id}",
                "kind": "webhook",
                "target": f"{repository}#{pr_number}",
                "status": "completed" if status == "done" else status,
                "phase": "Review complete" if status == "done" else f"Webhook review {status}",
                "error": None if status != "failed" else "Review failed; see worker logs",
                "result": result,
            }
        )
    return reviews


class DashboardASGI:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        state: DashboardState | None = None,
        html: str = "",
    ) -> None:
        self.settings = settings or get_settings()
        self.state = state or DashboardState()
        self.html = html or DASHBOARD_HTML

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            return
        method = scope["method"]
        path = scope["path"]
        if method == "GET" and path == "/":
            await self._reply(send, HTTPStatus.OK, self.html.encode(), "text/html; charset=utf-8")
            return
        if method == "GET" and path == "/api/reviews":
            jobs = [_job_payload(job, include_result=False) for job in self.state.jobs.values()]
            webhook_reviews = _load_webhook_reviews(
                Path(os.getenv("REVIEWER_WEBHOOK_DB", "deliveries.sqlite3"))
            )
            await self._json(send, HTTPStatus.OK, {"reviews": (jobs + webhook_reviews)[-20:]})
            return
        if method == "GET" and path == "/api/evaluation":
            await self._json(send, HTTPStatus.OK, {"report": _load_evaluation_report()})
            return
        if method == "GET" and path.startswith("/api/reviews/"):
            review_id = path.rsplit("/", 1)[-1]
            job = self.state.jobs.get(review_id)
            if job is None:
                if review_id.startswith("webhook:"):
                    records = _load_webhook_reviews(
                        Path(os.getenv("REVIEWER_WEBHOOK_DB", "deliveries.sqlite3"))
                    )
                    record = next((item for item in records if item["id"] == review_id), None)
                    if record is not None:
                        await self._json(send, HTTPStatus.OK, record)
                        return
                await self._json(send, HTTPStatus.NOT_FOUND, {"error": "Review not found"})
            else:
                await self._json(send, HTTPStatus.OK, _job_payload(job))
            return
        if method == "POST" and path == "/api/reviews":
            try:
                body = await self._read_json(receive)
                kind = str(body.get("kind", ""))
                if kind not in {"local", "pr"}:
                    raise ValueError("kind must be local or pr")
                target = str(body.get("folder" if kind == "local" else "repository", "")).strip()
                if not target:
                    raise ValueError(f"{kind} target is required")
                if kind == "pr":
                    PullRequestRef.parse(target, int(body.get("number", 0)))
                job = DashboardJob(id=uuid.uuid4().hex, kind=kind, target=target)
                self.state.jobs[job.id] = job
                task = asyncio.create_task(_execute_job(job, body, self.settings))
                self.state.tasks.add(task)
                task.add_done_callback(self.state.tasks.discard)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                await self._json(send, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            else:
                await self._json(send, HTTPStatus.ACCEPTED, _job_payload(job, include_result=False))
            return
        await self._json(send, HTTPStatus.NOT_FOUND, {"error": "Not found"})

    @staticmethod
    async def _read_json(receive: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        chunks: list[bytes] = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        payload = json.loads(b"".join(chunks))
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        return payload

    @staticmethod
    async def _json(
        send: Callable[[dict[str, Any]], Awaitable[None]], status: HTTPStatus, payload: Any
    ) -> None:
        await DashboardASGI._reply(
            send, status, json.dumps(payload).encode("utf-8"), "application/json"
        )

    @staticmethod
    async def _reply(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status: HTTPStatus,
        body: bytes,
        content_type: str,
    ) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": int(status),
                "headers": [
                    (b"content-type", content_type.encode("ascii")),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def serve_dashboard() -> None:
    """Run the local dashboard."""

    uvicorn.run(
        DashboardASGI(),
        host=os.getenv("REVIEWER_DASHBOARD_HOST", "127.0.0.1"),
        port=int(os.getenv("REVIEWER_DASHBOARD_PORT", "8090")),
        limit_concurrency=32,
        timeout_keep_alive=5,
        access_log=False,
        lifespan="off",
    )


DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Reviewer AI / control room</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Space+Grotesk:wght@400;500;600;700&display=swap');
:root{--ink:#17211f;--muted:#66736e;--line:#d5ded8;--paper:#f5f7f3;--panel:#fff;--lime:#d7f36b;--red:#e86b55;--amber:#f3b84b;--green:#5cb889;--blue:#8eb8de}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font-family:'Space Grotesk',sans-serif}
button,input{font:inherit}button{cursor:pointer}.shell{display:grid;grid-template-columns:244px 1fr;min-height:100vh}
aside{padding:28px 20px;border-right:1px solid var(--line);background:#eef3ed;display:flex;flex-direction:column;gap:40px}
.brand{font-size:20px;font-weight:700;letter-spacing:-.04em}.brand span{display:block;color:var(--muted);font:500 11px 'DM Mono';letter-spacing:.08em;margin-top:8px}
nav{display:grid;gap:8px}nav button{border:0;background:transparent;text-align:left;padding:12px 14px;border-radius:10px;color:var(--muted);font-weight:600}nav button.active,nav button:hover{background:var(--ink);color:var(--lime)}
.aside-note{margin-top:auto;border-top:1px solid var(--line);padding-top:18px;color:var(--muted);font-size:12px;line-height:1.55}.aside-note strong{color:var(--ink)}
main{max-width:1280px;width:100%;padding:38px 48px 64px}.top{display:flex;justify-content:space-between;align-items:end;border-bottom:1px solid var(--line);padding-bottom:28px;margin-bottom:28px}
h1{font-size:42px;line-height:1;margin:0;letter-spacing:-.06em}.lede{color:var(--muted);max-width:520px;margin:12px 0 0;line-height:1.5}.status{font:500 12px 'DM Mono';color:var(--muted)}.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--green);margin-right:7px}
.view{display:none}.view.active{display:block}.grid{display:grid;grid-template-columns:1.1fr .9fr;gap:20px}.panel{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:22px;box-shadow:0 6px 24px #17211f08}.panel h2{margin:0 0 18px;font-size:17px;letter-spacing:-.02em}
.run-tabs{display:flex;gap:6px;margin-bottom:18px}.run-tabs button{border:1px solid var(--line);background:#f7faf6;color:var(--muted);padding:9px 13px;border-radius:8px;font-weight:600}.run-tabs button.active{background:var(--ink);color:var(--lime);border-color:var(--ink)}
label{display:block;color:var(--muted);font-size:12px;font-weight:600;margin:14px 0 7px}input{width:100%;border:1px solid var(--line);background:#fbfdfb;padding:12px 13px;border-radius:8px;color:var(--ink);outline:none}input:focus{border-color:var(--ink);box-shadow:0 0 0 3px #d7f36b66}
.row{display:grid;grid-template-columns:1fr 100px;gap:10px}.options{display:flex;gap:16px;color:var(--muted);font-size:12px;margin:17px 0}.options label{margin:0;font-weight:400}.options input{width:auto;margin-right:5px;accent-color:var(--ink)}
.primary{border:0;background:var(--ink);color:var(--lime);padding:12px 17px;border-radius:8px;font-weight:700}.primary:disabled{opacity:.5;cursor:wait}.hint{font-size:12px;color:var(--muted);line-height:1.45;margin:13px 0 0}
.stat-strip{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:20px}.stat{padding:16px;background:#edf5d4;border-radius:12px}.stat b{display:block;font-size:27px;letter-spacing:-.06em}.stat span{font:500 10px 'DM Mono';color:var(--muted);text-transform:uppercase}
.jobs{display:grid;gap:8px;max-height:300px;overflow:auto}.job{border:1px solid var(--line);border-radius:10px;padding:12px;display:grid;grid-template-columns:1fr auto;gap:4px;cursor:pointer}.job:hover{border-color:var(--ink)}.job strong{font-size:13px}.job small{color:var(--muted);font:11px 'DM Mono'}.badge{font:10px 'DM Mono';padding:5px 7px;border-radius:5px;background:#e8eee8;height:max-content}.badge.running{background:var(--blue)}.badge.completed{background:var(--lime)}.badge.failed{background:#ffd9d1}.empty{color:var(--muted);font-size:13px;padding:18px 0}
.details{margin-top:20px}.detail-head{display:flex;justify-content:space-between;gap:20px;align-items:start}.detail-head h2{margin-bottom:5px}.detail-meta{font:11px 'DM Mono';color:var(--muted)}.findings{display:grid;gap:10px;margin-top:18px}.finding{border-left:4px solid var(--amber);background:#fbfcf9;padding:14px 15px;border-radius:0 9px 9px 0}.finding.critical{border-color:var(--red)}.finding.high{border-color:#e99549}.finding-title{font-weight:700}.finding-meta{font:11px 'DM Mono';color:var(--muted);margin:7px 0}.finding p{margin:6px 0;color:#43504b;font-size:13px;line-height:1.45}.fix{font-size:12px;color:var(--ink);font-weight:600}.code{background:#17211f;color:#d7f36b;padding:10px;border-radius:7px;display:block;margin-top:9px;white-space:pre-wrap;font:12px 'DM Mono'}
.eval{max-width:900px}.metric-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:20px}.metric{border-top:3px solid var(--ink);padding:15px 0}.metric b{font-size:28px}.metric span{display:block;color:var(--muted);font-size:12px;margin-top:4px}.table{width:100%;border-collapse:collapse;font-size:13px}.table th,.table td{text-align:left;padding:11px 8px;border-bottom:1px solid var(--line)}.table th{color:var(--muted);font:11px 'DM Mono';text-transform:uppercase}
@media(max-width:850px){.shell{grid-template-columns:1fr}aside{border-right:0;border-bottom:1px solid var(--line);padding:18px;gap:18px}nav{display:flex}.aside-note{display:none}main{padding:28px 18px}.top{display:block}h1{font-size:36px}.status{display:block;margin-top:20px}.grid{grid-template-columns:1fr}.metric-grid{grid-template-columns:repeat(2,1fr)}}
</style>
</head>
<body><div class="shell"><aside><div class="brand">Reviewer AI<span>LOCAL CONTROL ROOM</span></div>
<nav><button class="active" data-view="run">Run a review</button><button data-view="history">Review history</button><button data-view="eval">Evaluation</button></nav>
<div class="aside-note"><strong>Safe by default.</strong><br>Reviews read source and diffs. Generated fixes stay in memory; nothing is written or committed.</div></aside>
<main><header class="top"><div><h1>See what changed.</h1><p class="lede">Start a pull request or local-folder review, then follow triage, specialists, and findings in one quiet control room.</p></div><div class="status"><i class="dot"></i><span id="connection">dashboard ready</span></div></header>
<section id="run" class="view active"><div class="grid"><div class="panel"><h2>Start a review</h2><div class="run-tabs"><button class="active" data-kind="local">Local folder</button><button data-kind="pr">GitHub PR</button></div>
<form id="review-form"><div id="local-fields"><label for="folder">Folder path</label><input id="folder" placeholder="C:\projects\my-app" required><div class="options"><label><input type="checkbox" id="offline"> parser-only mode</label><label><input type="checkbox" id="no-fixes"> skip code fixes</label></div></div>
<div id="pr-fields" style="display:none"><label for="repository">Repository</label><input id="repository" placeholder="owner/repository"><div class="row"><div><label for="number">Pull request</label><input id="number" type="number" min="1" placeholder="42"></div></div></div>
<button class="primary" id="run-button">Run local review</button><p class="hint">The server stays on this machine. API keys remain in your environment.</p></form></div>
<div class="panel"><h2>What is happening</h2><div class="stat-strip"><div class="stat"><b id="active-count">0</b><span>active runs</span></div><div class="stat"><b id="finding-count">—</b><span>latest findings</span></div><div class="stat"><b id="review-count">0</b><span>runs this session</span></div></div><div id="recent-jobs" class="jobs"><div class="empty">No reviews yet. Start with a folder path or PR.</div></div></div></div><div id="details" class="panel details"><div class="empty">Select a run to inspect its findings and reviewer output.</div></div></section>
<section id="history" class="view"><div class="panel"><h2>Review history</h2><div id="history-jobs" class="jobs"><div class="empty">No reviews yet.</div></div></div></section>
<section id="eval" class="view"><div class="panel eval"><h2>Evaluation report</h2><div id="evaluation"><div class="empty">Loading eval-report.json…</div></div></div></section>
</main></div>
<script>
const state={kind:'local',selected:null,jobs:[]};const $=s=>document.querySelector(s);
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));b.classList.add('active');document.querySelectorAll('.view').forEach(x=>x.classList.remove('active'));$('#'+b.dataset.view).classList.add('active');if(b.dataset.view==='eval')loadEval()});
document.querySelectorAll('.run-tabs button').forEach(b=>b.onclick=()=>{document.querySelectorAll('.run-tabs button').forEach(x=>x.classList.remove('active'));b.classList.add('active');state.kind=b.dataset.kind;$('#local-fields').style.display=state.kind==='local'?'block':'none';$('#pr-fields').style.display=state.kind==='pr'?'block':'none';$('#run-button').textContent=state.kind==='local'?'Run local review':'Review pull request'});
$('#review-form').onsubmit=async e=>{e.preventDefault();const button=$('#run-button');button.disabled=true;const body=state.kind==='local'?{kind:'local',folder:$('#folder').value,offline:$('#offline').checked,no_fixes:$('#no-fixes').checked}:{kind:'pr',repository:$('#repository').value,number:Number($('#number').value)};try{const r=await fetch('/api/reviews',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});const data=await r.json();if(!r.ok)throw Error(data.error);state.selected=data.id;poll();}catch(err){alert(err.message)}finally{button.disabled=false}};
async function poll(){const r=await fetch('/api/reviews');const data=await r.json();state.jobs=data.reviews;renderJobs();if(state.selected){const d=await (await fetch('/api/reviews/'+state.selected)).json();renderDetail(d);if(d.status==='running'||d.status==='queued')setTimeout(poll,900)}}
function renderJobs(){const html=state.jobs.slice().reverse().map(j=>`<div class="job" onclick="selectJob('${j.id}')"><div><strong>${esc(j.target)}</strong><small>${j.kind==='local'?'local snapshot':'GitHub pull request'} · ${esc(j.phase)}</small></div><span class="badge ${j.status}">${j.status}</span></div>`).join('')||'<div class="empty">No reviews yet. Start with a folder path or PR.</div>';$('#recent-jobs').innerHTML=html;$('#history-jobs').innerHTML=html;$('#active-count').textContent=state.jobs.filter(j=>j.status==='running'||j.status==='queued').length;$('#review-count').textContent=state.jobs.length}
window.selectJob=id=>{state.selected=id;poll()};function renderDetail(d){if(d.status==='failed'){$('#details').innerHTML=`<div class="detail-head"><div><h2>Review failed</h2><div class="detail-meta">${esc(d.target)}</div></div><span class="badge failed">failed</span></div><p class="hint">${esc(d.error||'Unknown error')}</p>`;return}if(!d.result){$('#details').innerHTML=`<div class="detail-head"><div><h2>${esc(d.phase)}</h2><div class="detail-meta">${esc(d.target)}</div></div><span class="badge running">${d.status}</span></div>`;return}const findings=d.result.findings||[];$('#finding-count').textContent=findings.length;$('#details').innerHTML=`<div class="detail-head"><div><h2>${findings.length?findings.length+' findings':'Clean review'}</h2><div class="detail-meta">${esc(d.target)} · ${esc(d.result.mode||'pull request')}</div></div><span class="badge completed">completed</span></div><div class="findings">${findings.map(f=>`<article class="finding ${f.severity}"><div class="finding-title">${esc(f.title)}</div><div class="finding-meta">${esc(f.severity)} · ${esc(f.category)} · ${esc(f.file)}:${f.line} · ${Math.round(f.confidence*100)}% confidence</div><p>${esc(f.rationale)}</p><div class="fix">Suggested fix: ${esc(f.suggested_fix)}</div>${f.code_edit?`<code class="code">${esc(f.code_edit.replacement)}</code>`:''}</article>`).join('')||'<div class="empty">No high-confidence findings survived verification.</div>'}</div>`}
async function loadEval(){const d=await (await fetch('/api/evaluation')).json();const r=d.report;if(!r){$('#evaluation').innerHTML='<div class="empty">No eval-report.json found at the project root.</div>';return}const t=r.totals;$('#evaluation').innerHTML=`<div class="metric-grid"><div class="metric"><b>${Math.round(t.precision*100)}%</b><span>precision</span></div><div class="metric"><b>${Math.round(t.recall*100)}%</b><span>recall</span></div><div class="metric"><b>${t.cases}</b><span>cases</span></div><div class="metric"><b>${Number(t.average_latency_seconds).toFixed(3)}s</b><span>avg latency</span></div></div><table class="table"><thead><tr><th>Specialist</th><th>Precision</th><th>Recall</th><th>TP</th></tr></thead><tbody>${Object.entries(r.per_specialist||{}).map(([k,v])=>`<tr><td>${esc(k)}</td><td>${Math.round(v.precision*100)}%</td><td>${Math.round(v.recall*100)}%</td><td>${v.true_positives}</td></tr>`).join('')}</tbody></table>`}
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}poll();
</script></body></html>"""


if __name__ == "__main__":
    serve_dashboard()
