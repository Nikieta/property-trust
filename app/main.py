"""The web pages. Rules live in the other modules; this file only connects them to forms."""

import hashlib
import threading
from datetime import date
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import cleaning, db, store
from .csv_reader import CsvError
from .export import export_csv
from .merging import READY, REJECTED, REVIEW, Record, usable_values
from .rules import FIELDS, NUMBER_FIELDS, label, load_rules
from .summary import KEY_FIELDS

HERE = Path(__file__).parent
MAX_UPLOAD = 4_000_000  # Vercel refuses requests over 4.5 MB
MAX_CHANGES_SHOWN = 1000
PAGE_SIZE = 10
MONEY = {"list_price", "arv_estimate", "repair_estimate", "rent_estimate_monthly"}


def show(value, field: str = "") -> str:
    if value is None or value == "":
        return "blank"
    if field in MONEY and isinstance(value, (int, float)):
        return f"${value:,}"
    if field in ("sqft", "lot_sqft") and isinstance(value, (int, float)):
        return f"{value:,}"
    return str(value)


def create_app(database: Path | str | None, rules_path: Path) -> FastAPI:
    """database is a SQLite path, a Postgres address, or None if none is connected yet."""
    rules = load_rules(rules_path)
    app = FastAPI(title="Property Trust", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(
        id=id, label=label, show=show, FIELDS=FIELDS, KEY_FIELDS=KEY_FIELDS, rules=rules,
        STATUS_WORDS={READY: "Ready", REVIEW: "Needs review", REJECTED: "Rejected"},
    )

    def person_of(request: Request) -> str:
        return unquote(request.cookies.get("person", ""))

    def page(request: Request, name: str, status_code: int = 200, **context):
        context["person"] = person_of(request)
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def problem(request: Request, message: str, status_code: int = 400, link: str | None = None):
        name = "_error.html" if "hx-request" in request.headers else "error.html"
        return page(request, name, status_code, message=message, link=link)

    @app.exception_handler(store.StoreError)
    def refused(request: Request, error: store.StoreError):
        batch_id = getattr(error, "batch_id", None)
        return problem(request, str(error), 409, f"/imports/{batch_id}" if batch_id else None)

    @app.exception_handler(CsvError)
    def bad_csv(request: Request, error: CsvError):
        return problem(request, f"{error} Nothing was imported.")

    @app.exception_handler(404)
    def not_found(request: Request, _error):
        return problem(request, "That page doesn't exist.", 404)

    def need_person(request: Request) -> str:
        person = person_of(request)
        if not person:
            raise store.StoreError("Enter your name at the top of the page first. Every action is logged with a name.")
        return person

    setup_lock, setup_done = threading.Lock(), threading.Event()

    class Database:
        """One connection per request. The first one also creates the tables if needed."""
        def __enter__(self):
            if database is None:
                raise store.StoreError("No database is connected yet. In Vercel, open Storage, add Neon, then redeploy.")
            self.conn = db.connect(database)
            with setup_lock:
                if not setup_done.is_set():
                    self.conn.create_tables()
                    store.refresh_after_rule_change(self.conn, rules)
                    setup_done.set()
            return self.conn

        def __exit__(self, *_):
            self.conn.close()

    @app.get("/health")
    def health():
        """The host calls this to check that the app is up and can read its database."""
        with Database() as conn:
            conn.execute("SELECT COUNT(*) FROM batches").fetchone()
        return {"status": "ok"}

    # ---- Imports ----

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        with Database() as conn:
            batches = store.list_batches(conn)
            result = store.current_result(conn, rules)
        totals = {name: sum(r.status == name for r in result.records) for name in (READY, REVIEW, REJECTED)}
        return page(request, "home.html", batches=batches, totals=totals)

    @app.post("/person")
    def set_person(request: Request, person: str = Form("")):
        # Only ever go back to one of our own pages.
        # Compare hosts only: behind a host's HTTPS the app itself sees plain http.
        came_from = urlsplit(request.headers.get("referer", ""))
        back = "/"
        if came_from.netloc == request.headers.get("host") and not came_from.path.startswith("//"):
            back = (came_from.path or "/") + (f"?{came_from.query}" if came_from.query else "")
        response = RedirectResponse(back, 303)
        response.set_cookie("person", quote(" ".join(person.split())[:60]), max_age=31_536_000, httponly=True, samesite="lax")
        return response

    @app.post("/imports")
    def upload(request: Request, file: UploadFile = File(...)):
        person = need_person(request)
        content = file.file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise CsvError("The file is over 4 MB. Split it and try again.")
        with Database() as conn:
            batch_id = store.stage(conn, file.filename or "upload.csv", content, person, rules, date.today())
        return RedirectResponse(f"/imports/{batch_id}", 303)

    @app.get("/imports/{batch_id}", response_class=HTMLResponse)
    def import_page(request: Request, batch_id: int):
        with Database() as conn:
            batch = store.get_batch(conn, batch_id)
            if not batch:
                return problem(request, "That import doesn't exist.", 404)
            context = {"batch": batch, "summary": batch["summary"], "previous": {}, "open": [], "rejected": [], "changes": []}
            if not batch["missing_columns"]:
                live, result = store.batch_preview(conn, batch_id, rules)
                if batch["status"] == "published":
                    # The score is frozen at publishing. What is still open is live.
                    context["summary"] = {**batch["summary"], "status": live["status"], "problems": live["problems"]}
                elif batch["status"] != "rolled_back":
                    context["summary"] = live
                context["previous"] = store.previous_quality(conn, batch)
                rows = store.load_rows(conn, batch_id)
                ids = {row.id for row in rows}
                touched = [r for r in result.records if any(row.id in ids for row in r.rows)]
                lines = store.line_numbers(conn, batch_id)
                context["open"] = [r for r in touched if r.status == REVIEW]
                context["rejected"] = (
                    [(f"Line {lines[row.id]['line']}", " / ".join(v for v in list(lines[row.id]["data"].values())[:6] if v), row.reject_reason)
                     for row in rows if row.reject_reason]
                    + [(f"Line {lines[row.id]['line']}", r.title, r.reject_reason)
                       for r in touched if r.status == REJECTED for row in r.rows if row.id in ids])
                context["changes"] = [
                    {**change, "line": lines[row.id]["line"]} for row in rows for change in row.changes]
        return page(request, "import.html", max_changes=MAX_CHANGES_SHOWN, **context)

    @app.post("/imports/{batch_id}/{action}")
    def import_action(request: Request, batch_id: int, action: str, note: str = Form("")):
        person = need_person(request)
        with Database() as conn:
            if action == "publish":
                store.publish(conn, batch_id, person, rules, note.strip())
            elif action == "discard":
                store.discard(conn, batch_id, person)
            elif action == "rollback":
                store.roll_back(conn, batch_id, person, rules)
            else:
                return problem(request, "That action doesn't exist.", 404)
        return RedirectResponse(f"/imports/{batch_id}", 303)

    # ---- Review ----

    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request, kind: str = "all", start: int = 0):
        with Database() as conn:
            result = store.current_result(conn, rules)
            numbers = store.record_ids(conn, result)
        by_group = {id(r.group): r for r in result.records}
        pairs = [(by_group[id(m.a)], by_group[id(m.b)], m.reason) for m in result.near_matches]
        conflicts, gaps = [], []
        for record in result.records:
            if record.status == REVIEW and record.issues:
                is_gap = all(issue.kind in ("missing", "incomplete", "impossible", "unreadable") for issue in record.issues)
                (gaps if is_gap else conflicts).append(record)
        queues = {"pairs": pairs, "conflicts": conflicts, "gaps": gaps}
        items = [(name, item) for name, queue in queues.items() if kind in ("all", name) for item in queue]
        start = max(start, 0)
        return page(
            request, "review.html", items=items[start:start + PAGE_SIZE], total=len(items), start=start, size=PAGE_SIZE,
            kind=kind, counts={name: len(queue) for name, queue in queues.items()}, numbers=numbers,
            version=version, lookalikes=result.lookalikes)

    def find_record(conn, number: int):
        """Return (result, numbers, record). A merged-away number leads to the record that absorbed it."""
        result = store.current_result(conn, rules)
        numbers = store.record_ids(conn, result)
        home = conn.execute("SELECT home_key FROM home_ids WHERE id = ?", (number,)).fetchone()
        record = result.by_key().get(home["home_key"]) if home else None
        return result, numbers, record

    @app.post("/records/{number}/decide")
    def decide(request: Request, number: int, action: str = Form(...), seen: str = Form(...), field: str = Form(""),
               value: str = Form(""), note: str = Form("")):
        person, note = need_person(request), " ".join(note.split())[:500]
        with Database() as conn:
            with db.transaction(conn):
                _, _, record = find_record(conn, number)
                if not record:
                    raise store.StoreError("That record is no longer published.")
                _check_unchanged(seen, record)
                if action == "undo":
                    store.save_decision(conn, rules, person, "undo", record.keys, note=note)
                elif action == "reject":
                    if not note:
                        raise store.StoreError("Say why you're rejecting this record.")
                    store.save_decision(conn, rules, person, "reject", record.keys, note=note)
                else:
                    chosen = _chosen_value(record, action, field, value)
                    store.save_decision(conn, rules, person, "set", record.keys, field=field, value=chosen,
                                        evidence=usable_values(field, record.rows), note=note)
            return decided(request, conn, number)

    def decided(request: Request, conn, number: int):
        if "hx-request" not in request.headers:
            return RedirectResponse(f"/records/{number}", 303)
        _, numbers, record = find_record(conn, number)
        return page(request, "_decided.html", record=record, number=numbers[id(record)], version=version)

    def _chosen_value(record: Record, action: str, field: str, value: str):
        issue = next((i for i in record.issues if i.field == field), None)
        if field != "city" and field not in FIELDS:
            raise store.StoreError("That field can't be changed.")
        if action == "approve":
            if not issue or issue.suggestion is None:
                raise store.StoreError("There is no suggested value to approve.")
            return issue.suggestion
        if action == "unknown":
            if field in ("city", "list_price"):
                raise store.StoreError(f"A listing needs a {label(field).lower()}. Enter one or reject the record.")
            return None
        if action != "edit":
            raise store.StoreError("That action doesn't exist.")
        return parse_answer(field, value, record.group.state)

    def parse_answer(field: str, value: str, state: str):
        """Typed answers go through the same checks as imported ones."""
        text = " ".join(value.split())
        if field == "city":
            if not text:
                raise store.StoreError("Enter a city.")
            return cleaning.clean_city(text, state, rules)[0]
        if field == "zip":
            cell, _ = cleaning.clean_zip(text, text, state)
        elif field in NUMBER_FIELDS:
            cell = cleaning.clean_number(text, text, field, rules)
        elif field == "listed_date":
            cell = cleaning.clean_listed_date(text, text, {"-": None, "/": None}, date.today())
        else:
            cell = cleaning.clean_choice(text, text, rules[f"{field}_aliases"])
        if cell.value is None:
            limit = rules["limits"].get(field)
            allowed = f" It must be between {limit['min']:,} and {limit['max']:,} (set in rules.yaml)." if limit else ""
            raise store.StoreError(f'"{text}" can\'t be used as the {label(field)}.{allowed}')
        return cell.value

    @app.post("/pairs/decide")
    def decide_pair(request: Request, a: int = Form(...), b: int = Form(...), action: str = Form(...),
                    seen: str = Form(...), note: str = Form("")):
        person = need_person(request)
        if action not in ("same", "different"):
            raise store.StoreError("That action doesn't exist.")
        with Database() as conn:
            with db.transaction(conn):
                result = store.current_result(conn, rules)
                numbers = store.record_ids(conn, result)
                by_number = {numbers[id(record)]: record for record in result.records}
                first, second = by_number.get(a), by_number.get(b)
                if not first or not second or not any(
                        {id(m.a), id(m.b)} == {id(first.group), id(second.group)} for m in result.near_matches):
                    raise store.StoreError("This pair has already been settled. Reload the page.")
                _check_unchanged(seen, first, second)
                store.save_decision(conn, rules, person, action, first.keys, second.keys, note=" ".join(note.split())[:500])
            return decided(request, conn, a)

    def version(*records: Record) -> str:
        """Changes whenever what the reviewer is looking at changes."""
        facts = [(sorted(r.keys), [row.id for row in r.rows], r.status, [i.message for i in r.issues],
                  [f.value for f in r.fields.values()]) for r in records]
        return hashlib.sha256(repr(facts).encode()).hexdigest()[:16]

    def _check_unchanged(seen: str, *records: Record) -> None:
        if seen != version(*records):
            raise store.StoreError("This record changed after you opened it. Reload the page and look again.")

    # ---- Records ----

    @app.get("/records", response_class=HTMLResponse)
    def record_list(request: Request, status: str = "all", q: str = ""):
        with Database() as conn:
            result = store.current_result(conn, rules)
            numbers = store.record_ids(conn, result)
        words = q.lower().split()
        found = [r for r in result.records if status in ("all", r.status)
                 and all(word in f"{r.title} {r.fields['zip'].value}".lower() for word in words)]
        found.sort(key=lambda r: numbers[id(r)])
        name = "_records.html" if "hx-request" in request.headers else "records.html"
        return page(request, name, records=found, numbers=numbers, status=status, q=q)

    @app.get("/records/{number}", response_class=HTMLResponse)
    def record_page(request: Request, number: int):
        with Database() as conn:
            result, numbers, record = find_record(conn, number)
            if not record:
                gone = [dict(row) for row in conn.execute("SELECT * FROM changes WHERE record_id = ? ORDER BY id", (number,))]
                if not gone:
                    return problem(request, "That record doesn't exist.", 404)
                return page(request, "gone.html", number=number, history=gone)
            if numbers[id(record)] != number:
                return RedirectResponse(f"/records/{numbers[id(record)]}", 303)
            raw = store.raw_rows(conn, [row.id for row in record.rows])
            history = store.history(conn, record, number)
            decisions = [d for d in store.load_decisions(conn) if record.keys & {*d["keys"], *d["other_keys"]}]
        return page(request, "record.html", record=record, number=number, raw=raw, history=history,
                    decisions=decisions, version=version)

    @app.get("/export.csv")
    def export():
        with Database() as conn:
            result = store.current_result(conn, rules)
            text = export_csv(result.records, store.record_ids(conn, result))
        return Response(text, media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="clean-properties-{date.today()}.csv"'})

    return app
