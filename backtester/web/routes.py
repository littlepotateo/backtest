"""Dashboard routes for data, strategies, papers and housekeeping (JSON for the page scripts)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from backtester import diagnostics, settings
from backtester.data import service
from backtester.data.cache import INTERVAL_SECONDS, Cache
from backtester.data.yahoo import _INTERVALS, DataError
from backtester.hub import Hub
from backtester.research import Library
from backtester import claude_code
from backtester.errors import CodedError
from backtester.research import claude_jobs
from backtester.research.ingest import PaperError, read_pdf
from backtester.research.requests import Requests
from backtester.version import server_version
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.exception_handlers import http_exception_handler as default_http_handler
from backtester.research.search import search_papers
from backtester.web import data as D
from backtester.web import strategies as S
from backtester.web import strategy_store as S_store

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _symbols_from(text: str) -> list[str]:
    """Upper-case tickers from a comma- or space-separated field (at most 10)."""
    out = [s.strip().upper() for s in re.split(r"[,\s]+", text or "") if s.strip()]
    return out[:10]
PAPER_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,120}$")


def error_page(request: Request, e: Exception, code: str, status: int = 500) -> HTMLResponse:
    """A readable page for a failure while building a page, in place of the bare 'Internal Server Error'.
    It stands alone (no template) so it still works when the shared page layout is what failed."""
    import html
    import traceback
    frames = "\n".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}: {(f.line or '').strip()}"
                       for f in traceback.extract_tb(e.__traceback__)[-6:])
    expected = isinstance(e, CodedError)
    what = html.escape(str(e)) if expected else f"{html.escape(type(e).__name__)}: {html.escape(str(e))}"
    body = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Problem [{code}]</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:820px;margin:40px auto;padding:0 16px;color:#1a1a19}}
code,pre{{background:#f0efec;border-radius:6px;padding:2px 6px}}pre{{padding:12px;overflow:auto;font-size:13px}}</style></head><body>
<h1>The dashboard could not build this page</h1>
<p><strong>{what}</strong></p><p>Error code: <code>{code}</code> &nbsp; Page: <code>{html.escape(request.url.path)}</code>
&nbsp; Server version: <code>{html.escape(server_version())}</code></p>
{'' if expected else '<p>This is a bug or an unreadable file in your project folders. Send me the code and the lines below.</p>'}
{'' if expected else f'<details open><summary>Where it happened</summary><pre>{html.escape(frames)}</pre></details>'}
<p>If it says a package is missing, or the server may be old: close the dashboard and start it again with <code>start.sh</code>
(Mac: <code>Start Backtester.command</code>, Windows: <code>start.bat</code>). The terminal window running the dashboard has the full details.
Codes are explained in <code>docs/error-codes.md</code>.</p><p><a href="/data">Data page</a> · <a href="/">Home</a></p></body></html>"""
    return HTMLResponse(body, status_code=status)


def fail(message: str, status: int = 400, code: str | None = None) -> JSONResponse:
    """An error answer: a plain message plus a short code the user can quote (see docs/error-codes.md)."""
    return JSONResponse({"error": message, "code": code or f"BT-HTTP-{status}"}, status_code=status)


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise DataError("The request was not understood.", "BT-HTTP-400")
    if not isinstance(data, dict):
        raise DataError("The request was not understood.", "BT-HTTP-400")
    return data


def check_interval(interval: str) -> str:
    if interval not in _INTERVALS or interval not in INTERVAL_SECONDS:
        raise DataError(f"Bar size must be one of: {', '.join(_INTERVALS)}.", "BT-DATA-003")
    return interval


def check_date(value, name: str = "start") -> str | None:
    value = (value or "").strip() if isinstance(value, str) else value
    if not value:
        return None
    if not DATE.match(value):
        raise DataError(f"The {name} date must look like 2005-01-31.", "BT-DATA-010")
    return value


def register(app: FastAPI, ctx) -> None:
    cache = Cache(ctx.cache_dir)
    tasks, runs_dir = ctx.tasks, ctx.runs_dir
    hub = Hub(ctx.root, ctx.lib_dir, ctx.cache_dir, ctx.jobs)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, e: Exception):
        import traceback
        traceback.print_exception(e)
        if isinstance(e, UnicodeError):
            code = "BT-FILE-001"
            message = ("A file could not be read or written because of a text-encoding problem (a character the computer's default "
                       "encoding does not have). Restart with start.bat / start.sh, which switch to UTF-8, and try again.")
            return fail(message, 500, code) if request.url.path.startswith("/api/") else error_page(request, e, code)
        if not request.url.path.startswith("/api/"):
            return error_page(request, e, "BT-HTTP-500")
        return fail(f"Something went wrong inside the dashboard ({type(e).__name__}). The terminal window running it has the details; "
                    f"if a package is missing, restart with start.sh.", 500)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException):
        """Plain 'Not Found' / 'Method Not Allowed' answers become explanations with a code."""
        if not request.url.path.startswith("/api/"):
            return await default_http_handler(request, e)
        if e.status_code == 404 and e.detail in ("Not Found", None, ""):
            return JSONResponse({"error": f"This dashboard server has no “{request.method} {request.url.path}” feature. The server is most likely "
                                           f"running an older version of the program than this page. Close it and start it again with start.sh "
                                           f"(Mac: Start Backtester.command, Windows: start.bat). Server version: {server_version()}.",
                                 "code": "BT-HTTP-404", "version": server_version()}, status_code=404)
        if e.status_code == 405:
            return fail(f"“{request.url.path}” does not accept {request.method} requests (the page and the server may be different versions).", 405)
        return fail(str(e.detail), e.status_code)

    @app.exception_handler(CodedError)
    async def coded_error(request: Request, e: CodedError):
        if not request.url.path.startswith("/api/") and request.method == "GET":
            return error_page(request, e, e.code, 500)
        return fail(str(e), 400, e.code)

    # --- tasks ---------------------------------------------------------------------------
    @app.get("/api/tasks/{task_id}")
    def task(task_id: str):
        t = tasks.get(task_id)
        return t if t else fail("No such task.", 404)

    @app.get("/api/tasks")
    def recent_tasks():
        return {"tasks": tasks.recent()}

    @app.post("/api/refresh")
    def refresh():
        return {"cleared": tasks.clear_finished()}

    # --- data ------------------------------------------------------------------------------
    @app.get("/api/data/list")
    def data_list():
        return {"datasets": service.dataset_table(cache)}

    @app.post("/api/data/fetch")
    async def data_fetch(request: Request):
        b = await body(request)
        start = check_date(b.get("start"))
        if b.get("items") is not None:
            items = []
            for it in b["items"][:40]:
                sym = service.clean_symbols(str(it.get("symbol", "")))[0]
                items.append((sym, check_interval(it.get("interval", "1d")), check_date(it.get("start")) or start))
        else:
            interval = check_interval(b.get("interval", "1d"))
            items = [(s, interval, start) for s in service.clean_symbols(str(b.get("symbols", "")))]

        def run(log):
            done, failed = [], []
            for sym, interval, st in items:
                try:
                    done.append(service.fetch_symbol(cache, sym, interval, st, log))
                except DataError as e:
                    log(f"{sym}: FAILED. {e}")
                    failed.append([sym, str(e)])
            if failed and not done:
                raise DataError("; ".join(f"{s}: {m}" for s, m in failed), "BT-DATA-011")
            log(f"Finished: {len(done)} downloaded" + (f", {len(failed)} failed." if failed else "."))
            return {"done": done, "failed": failed}
        title = "Download " + ", ".join(s for s, _, _ in items[:6]) + ("…" if len(items) > 6 else "")
        return {"task_id": tasks.submit(title, run)}

    @app.post("/api/data/rates")
    async def data_rates(request: Request):
        b = await body(request)
        start = check_date(b.get("start")) or "1990-01-01"
        return {"task_id": tasks.submit("Download interest rates", lambda log: service.fetch_rates(cache, start, log))}

    @app.post("/api/data/update")
    def data_update():
        return {"task_id": tasks.submit("Update all datasets", lambda log: service.update_all(cache, log))}

    @app.post("/api/data/upload")
    async def data_upload(request: Request):
        form = await request.form()
        files = [(f.filename, await f.read()) for f in form.getlist("files") if getattr(f, "filename", "")]
        if not files:
            raise DataError("Drop at least one .csv or .json price file.", "BT-DATA-007")
        if sum(len(c) for _, c in files) > 200 * 1024 * 1024:
            raise DataError("Those files are too large (limit 200 MB in total).", "BT-DATA-012")
        symbol = (form.get("symbol") or "").strip() or None
        interval = (form.get("interval") or "").strip() or None
        if symbol:
            symbol = service.clean_symbols(symbol)[0]
        if interval:
            check_interval(interval)

        try:
            utc_offset = float((form.get("utc_offset") or "0").strip() or 0)
        except ValueError:
            raise DataError("The time zone must be a number of hours from UTC, such as 3 or -5.", "BT-DATA-013")
        if not -12 <= utc_offset <= 14:
            raise DataError("The time zone must be between -12 and +14 hours from UTC.", "BT-DATA-013")

        def run(log):
            done, failed = [], []
            for name, content in files:
                try:
                    done.append(service.import_file(cache, name, content, symbol if len(files) == 1 else None, interval, log,
                                                    utc_offset_hours=utc_offset))
                except DataError as e:
                    log(f"{name}: FAILED. {e}")
                    failed.append([name, str(e)])
            if failed and not done:
                raise DataError("; ".join(f"{n}: {m}" for n, m in failed), "BT-DATA-011")
            return {"done": done, "failed": failed}
        return {"task_id": tasks.submit(f"Import {len(files)} file(s)", run)}

    @app.post("/api/data/delete")
    async def data_delete(request: Request):
        b = await body(request)
        service.delete_dataset(cache, service.clean_symbols(str(b.get("symbol", "")))[0], check_interval(b.get("interval", "1d")))
        return {"ok": True}

    @app.post("/api/data/check")
    def data_check():
        def run(log):
            results = diagnostics.run_checks(cache)
            for c in results:
                log(f"{'ok  ' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}" + (f"  → {c['hint']}" if not c["ok"] and c["hint"] else ""))
            if not all(c["ok"] for c in results):
                raise DataError("Some checks failed. See the lines above.", "BT-DATA-013")
            return {"checks": results}
        return {"task_id": tasks.submit("Check my setup", run)}

    # --- strategies --------------------------------------------------------------------------
    @app.get("/api/strategies")
    def strategies():
        return {"strategies": S.list_strategies(ctx.root)}

    @app.get("/api/strategies/needs")
    def strategy_needs(path: str, symbols: str = ""):
        found = [s for s in S.list_strategies(ctx.root) if s["path"] == path]
        if not found:
            return fail("No such strategy.", 404)
        strategy = dict(found[0])
        if symbols and not strategy["options_on"]:
            strategy["universe"] = _symbols_from(symbols)
        needs = S.data_needs(strategy, cache)
        return {"strategy": found[0], "needs": needs, "suggested_start": S.suggested_start(strategy, needs),
                "missing": [n for n in needs if not n["cached"]], "symbols": strategy["universe"]}

    @app.post("/api/strategies/coverage")
    async def strategy_coverage(request: Request):
        """Whether the cached data supports a run of this strategy on these symbols from this start (see data/coverage.py).
        A POST because it loads the strategy's code; only approved or shipped strategies are loaded (never drafts)."""
        from backtester.cli import load_strategy_class
        from backtester.data.coverage import coverage
        from backtester.errors import CodedError
        from backtester.web.strategy_store import runnable_file
        data = await body(request)
        try:
            p = runnable_file(ctx.root, str(data.get("path", "")))
        except CodedError as e:
            return fail(str(e), 400, e.code)
        try:
            cls = load_strategy_class(p)
        except SystemExit as e:
            return fail(str(e.code), 400, "BT-RUN-002")
        symbols = str(data.get("symbols") or "")
        syms = _symbols_from(symbols) if symbols else list(cls.universe)
        if symbols:
            try:
                cls = cls.with_universe(syms)
            except ValueError as e:
                return fail(str(e), 400, "BT-RUN-002")
        start = str(data.get("start") or "")
        start = start if DATE.match(start) else None
        end = str(data.get("end") or "")
        end = end if DATE.match(end) else None
        return coverage(cls, {}, syms, cls.interval, start, cache, options=bool(cls.options_on), end=end)

    # --- runs ---------------------------------------------------------------------------------
    @app.post("/api/runs/{run_id}/delete")
    def delete_run(run_id: str):
        try:
            d = D.safe_run_dir(runs_dir, run_id)
        except D.NotFound:
            return fail("No such run.", 404)
        shutil.rmtree(d)
        return {"ok": True}

    # --- settings ---------------------------------------------------------------------------------
    @app.get("/api/settings")
    def get_settings():
        return {"openalex_key_set": settings.is_set("openalex_api_key")}      # never the key itself

    @app.post("/api/settings")
    async def save_settings(request: Request):
        b = await body(request)
        key = str(b.get("openalex_api_key", "")).strip()
        if len(key) > 200 or any(c.isspace() for c in key):
            raise DataError("That does not look like a key.", "BT-SET-001")
        settings.set_value("openalex_api_key", key)
        return {"openalex_key_set": settings.is_set("openalex_api_key")}

    # --- papers ---------------------------------------------------------------------------------
    @app.get("/api/papers/search")
    def paper_search(q: str):
        return {"results": search_papers(q)}

    @app.post("/api/papers/add")
    async def paper_add(request: Request):
        b = await body(request)
        title = str(b.get("title", "")).strip()
        if not title:
            raise DataError("A paper needs a title.")
        lib = Library(ctx.lib_dir)
        year = int(b["year"]) if str(b.get("year") or "").isdigit() else None
        pid = lib.add(title, authors=str(b.get("authors", ""))[:500], year=year, venue=str(b.get("venue", ""))[:200],
                      url=str(b.get("url", ""))[:500], finding=str(b.get("finding", ""))[:3000], doi=str(b.get("doi", ""))[:200],
                      abstract=str(b.get("abstract", ""))[:3000], openalex_id=str(b.get("openalex_id", ""))[:40])
        return {"id": pid}

    @app.post("/api/requests")
    async def request_create(request: Request):
        b = await body(request)
        return Requests(ctx.lib_dir).create(str(b.get("query", "")), str(b.get("notes", "")))

    @app.get("/api/claude/status")
    def claude_status():
        return claude_code.status()

    @app.post("/api/claude/search")
    async def claude_search(request: Request):
        """Save the search as a request; if Claude Code is on this computer, run it now, otherwise hand back the line to paste."""
        b = await body(request)
        made = Requests(ctx.lib_dir).create(str(b.get("query", "")), str(b.get("notes", "")))
        if not claude_code.find_claude():
            return {"claude": False, "request": made, "help": claude_code.INSTALL_HELP}
        run = lambda log: claude_jobs.search_job(ctx.lib_dir, ctx.root, made["query"], made["notes"], made["id"], log)
        return {"claude": True, "request": made, "task_id": tasks.submit(f"Claude searches Consensus: {made['query'][:60]}", run)}

    @app.post("/api/papers/{pid}/analyse")
    def paper_analyse(pid: str):
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        try:
            title = Library(ctx.lib_dir).get(pid)["title"]
        except KeyError:
            return fail("No such paper.", 404)
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        run = lambda log: claude_jobs.analyse_job(ctx.lib_dir, ctx.root, pid, log)
        return {"task_id": tasks.submit(f"Claude analyses: {title[:60]}", run)}

    @app.post("/api/papers/{pid}/research")
    async def paper_research(pid: str, request: Request):
        """Claude researches the ticked assumptions (paper, Consensus, web search) and recommends choices and parameters."""
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        try:
            paper = Library(ctx.lib_dir).get(pid)
        except KeyError:
            return fail("No such paper.", 404)
        b = await body(request)
        items = b.get("items")
        known = len((paper.get("analysis") or {}).get("assumptions_needed") or [])
        if not (isinstance(items, list) and items and all(type(i) is int and 0 <= i < known for i in items)):
            return fail("Tick at least one assumption to research.", 400)
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        question = str(b.get("question", ""))[:600]
        run = lambda log: claude_jobs.research_job(ctx.lib_dir, ctx.root, pid, items, question, log)
        return {"task_id": tasks.submit(f"Claude researches assumptions: {paper['title'][:60]}", run)}

    @app.post("/api/papers/{pid}/pipeline")
    def paper_pipeline(pid: str):
        """The hub: research then coding, then wait for the user to approve the code."""
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        try:
            paper = Library(ctx.lib_dir).get(pid)
        except KeyError:
            return fail("No such paper.", 404)
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        if not hub.claim(pid):
            return fail("This paper's pipeline is already running.", 409)
        return {"task_id": tasks.submit(f"Pipeline: {paper['title'][:60]}", lambda log: hub.prepare(pid, log))}

    @app.post("/api/strategies/describe")
    async def strategy_describe(request: Request):
        """Claude describes a strategy file (optionally against a paper). The description is saved, not the code."""
        data = await body(request)
        rel = str(data.get("path", ""))
        pid = str(data.get("paper") or "") or None
        if pid and not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        from backtester.web import strategy_store as store
        store.strategy_file(ctx.root, rel)                     # refuse anything that is not a strategy file, before Claude is asked
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        run = lambda log: claude_jobs.describe_job(ctx.root, rel, pid, ctx.lib_dir, log)
        return {"task_id": tasks.submit(f"Claude describes: {rel.rsplit('/', 1)[-1]}", run)}

    @app.post("/api/runs/{run_id}/improve")
    def run_improve(run_id: str):
        """Claude reviews a validated run and proposes an improved version (a draft, never run until approved)."""
        try:
            D.safe_run_dir(ctx.runs_dir, run_id)
        except D.NotFound:
            return fail("No such run.", 404)
        if not (ctx.runs_dir / run_id / "validation.json").exists():
            return fail("Validate this strategy first (Validate this result), then ask Claude to improve it.", 400, "BT-RUN-002")
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        run = lambda log: claude_jobs.improve_job(ctx.root, run_id, ctx.cache_dir, log)
        return {"task_id": tasks.submit(f"Claude improves run {run_id[:15]}", run)}

    @app.post("/api/papers/{pid}/draft")
    def paper_draft(pid: str):
        """Claude drafts a strategy from the paper into the review queue (strategies/pending). Nothing runs from it."""
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        try:
            title = Library(ctx.lib_dir).get(pid)["title"]
        except KeyError:
            return fail("No such paper.", 404)
        if not claude_code.find_claude():
            raise claude_code.ClaudeError("Claude Code was not found on this computer. " + claude_code.INSTALL_HELP, "BT-CLAUDE-001")
        run = lambda log: claude_jobs.draft_job(ctx.lib_dir, ctx.root, ctx.cache_dir, pid, log)
        return {"task_id": tasks.submit(f"Claude drafts a strategy: {title[:60]}", run)}

    @app.post("/api/requests/{rid}/delete")
    def request_delete(rid: str):
        try:
            Requests(ctx.lib_dir).delete(rid)
        except KeyError:
            return fail("No such request.", 404)
        return {"ok": True}

    @app.post("/api/strategies/upload")
    async def strategy_upload(request: Request):
        """A .py file from the form: checked, then stored in strategies/user (or strategies/pending for a draft)."""
        form = await request.form()
        f = form.get("file")
        if f is None or not getattr(f, "filename", ""):
            raise CodedError("Choose a .py strategy file to upload.", "BT-RUN-002")
        if not f.filename.lower().endswith(".py"):
            raise CodedError("Only Python (.py) files can be added as strategies.", "BT-RUN-002")
        data = await f.read(S_store.MAX_BYTES + 1)           # never read more than the limit
        if len(data) > S_store.MAX_BYTES:
            raise CodedError(f"The file is larger than {S_store.MAX_BYTES // 1000} KB. Strategy files are a few kilobytes.", "BT-RUN-002")
        try:
            source = data.decode("utf-8")
        except UnicodeDecodeError:
            raise CodedError("The file is not plain UTF-8 text.", "BT-RUN-002")
        name = (form.get("name") or f.filename.rsplit(".", 1)[0]).strip()
        trusted = form.get("trusted") in ("on", "true", "1")
        description, edge = form.get("description") or "", form.get("edge") or ""
        # Cheap checks now, so a bad file is refused at once; the dry run (which executes the strategy) runs as a task.
        if not trusted:
            raise CodedError("Tick the box to confirm you trust this code: it runs on this computer with your permissions.", "BT-RUN-002")
        S_store.check_source(source)
        run = lambda log: S_store.add(ctx.root, ctx.cache_dir, name, source, status="approved", description=description, edge=edge,
                                      trusted=True)
        return {"task_id": tasks.submit(f"Check and add strategy {name[:40]}", run)}

    @app.post("/api/strategies/remove")
    async def strategy_remove(request: Request):
        data = await body(request)
        if data.get("confirm") is not True:
            raise CodedError("Confirm the removal first.", "BT-RUN-002")
        return {"moved_to": S_store.remove(ctx.root, str(data.get("path", "")))}

    @app.post("/api/strategies/approve")
    async def strategy_approve(request: Request):
        """Approve a draft. Its dry run executes the code, so it runs as a task the page follows; a failure leaves the draft."""
        data = await body(request)
        rel = str(data.get("path", ""))
        S_store._safe_rel(ctx.root, rel, ("pending",))              # refuse at once what is not a pending draft
        pid = hub.waiting_on(rel)
        def run(log):
            new = S_store.approve(ctx.root, rel, ctx.cache_dir)
            log(f"Approved {new}.")
            job = claude_jobs.link_approved_draft(ctx.root, ctx.jobs, new)
            if job:
                log(f"Validating it with the original run's settings (job {job}). Its run page will link the comparison.")
            if pid and hub.claim(pid):
                tasks.submit(f"Pipeline backtest: {Path(new).stem[:40]}", lambda more: hub.finish(pid, new, more))
                log("The pipeline goes on with the backtest; follow it on the Research page.")
            return {"path": new, "validation_job": job}
        return {"task_id": tasks.submit(f"Check and approve {Path(rel).stem[:40]}", run)}

    @app.post("/api/strategies/reject")
    async def strategy_reject(request: Request):
        data = await body(request)
        if data.get("confirm") is not True:
            raise CodedError("Confirm the rejection first.", "BT-RUN-002")
        S_store.reject(ctx.root, str(data.get("path", "")))
        hub.rejected(str(data.get("path", "")))
        return {"ok": True}

    @app.post("/api/papers/upload")
    async def paper_upload(request: Request):
        form = await request.form()
        lib = Library(ctx.lib_dir)
        out = []
        for f in form.getlist("files"):
            name = getattr(f, "filename", "")
            if not name:
                continue
            try:
                if not name.lower().endswith(".pdf"):
                    raise PaperError(f"{name} is not a PDF. Drop PDF files here.", "BT-PDF-006")
                data = await f.read()
                info = read_pdf(data, name)
                pid = lib.add(info["title"], authors=info["authors"], year=info["year"], doi=info["doi"],
                              abstract=info["abstract"], finding=info["abstract"][:600])
                lib.attach_pdf(pid, data, info["text"])
                out.append({"file": name, "ok": True, "id": pid, "title": info["title"], "pages": info["pages"],
                            "year": info["year"], "has_abstract": bool(info["abstract"]), "warning": info["warning"]})
            except PaperError as e:
                out.append({"file": name, "ok": False, "error": str(e), "code": e.code})
        if not out:
            raise PaperError("Drop at least one PDF file.", "BT-PDF-007")
        return {"results": out}

    @app.post("/api/papers/{pid}/update")
    async def paper_update(pid: str, request: Request):
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        b = await body(request)
        lib = Library(ctx.lib_dir)
        try:
            lib.get(pid)
            fields = {k: b[k] for k in ("title", "authors", "year", "venue", "url", "finding", "status", "claims_from_full_text") if k in b}
            if "claims" in b:
                fields["claims"] = [c for c in (b["claims"].splitlines() if isinstance(b["claims"], str) else b["claims"])]
            if "title" in fields and not str(fields["title"]).strip():
                raise DataError("A paper needs a title.")
            lib.update(pid, **fields)
        except KeyError:
            return fail("No such paper.", 404)
        except ValueError as e:
            raise DataError(str(e))
        return {"ok": True}

    @app.post("/api/papers/{pid}/delete")
    def paper_delete(pid: str):
        if not PAPER_ID.match(pid):
            return fail("No such paper.", 404)
        try:
            Library(ctx.lib_dir).delete(pid)
        except KeyError:
            return fail("No such paper.", 404)
        return {"ok": True}
