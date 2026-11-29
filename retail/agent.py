"""One bounded analysis turn, or one explicit report-library operation."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import re
import time
import uuid

from .domain import BackendError, Problem, REFUSE, SCHEMA
from .planning import FORBIDDEN, PRIVATE, offline, product_ids, retrieve
from .render import render

HELP = """Ask about revenue, product performance, states, buyers or the available data.
Try: Compare revenue for products 101 and 102 in Q1 2025
Then: Which months explain the gap?
Reports: create a report for Q1 2025 | save report | save report for Client X
Library: list reports | open report 1 | delete all reports mentioning Client X
         delete all the reports we made in this conversation | CANCEL | CONFIRM <code>
Session: scope | new conversation | help | exit"""
ERRORS = {
    "budget":"The warehouse quota or byte cap was reached. Try a narrower query or ask the project administrator to review the cap.",
    "timeout":"The query timed out. Please try again later.",
    "access":"The warehouse denied access. Check the billing project and read permissions.",
    "warehouse":"The warehouse is unavailable. Please try again later.",
    "syntax":"The warehouse rejected the query after the permitted repair.",
    "model_limit":"Gemini reached a rate limit. Please try again later.",
    "model_unavailable":"Gemini is unavailable. Check the model, key and network, then retry.",
    "model_format":"Gemini returned an unreadable plan. Please rephrase with a metric, period and grouping."}

class Audit:
    def __init__(self,path):
        self.path = path

    def emit(self, event):
        with self.path.open("a",encoding="utf8") as stream:
            stream.write(json.dumps(event,separators=(",",":"))+"\n")

class Agent:
    def __init__(self, warehouse, planner, library, audit, today, scope, tags=("Client X","Client Y")):
        self.warehouse, self.planner, self.lib = warehouse, planner, library
        self.audit, self.today, self.scope, self.tags = audit, today, tuple(scope), tags
        self.plan, self.result = None, None
        self.seq = 0

    def event(self, stage, **fields):
        try:
            self.audit.emit({"time":datetime.now(timezone.utc).isoformat(), "trace":self.trace,
                             "conversation":self.lib.conversation,"turn":self.seq,"stage":stage, **fields})
        except OSError:
            if stage == "received":
                raise Problem("The audit log is unavailable. Check storage before retrying.")
            self.log_degraded = True

    def turn(self, text):
        self.log_degraded = False
        self.seq += 1
        self.trace = uuid.uuid4().hex
        started = time.monotonic()
        outcome = "ok"
        try:
            self.event("received")
            answer = self.dispatch(text.strip())
        except Problem as exc:
            answer, outcome = str(exc), "declined"
        except BackendError as exc:
            self.event("provider_error", reason=exc.kind, job=getattr(exc,"job",None))
            answer, outcome = ERRORS[exc.kind], exc.kind
        except Exception as exc:
            # No provider, database or exception text crosses this boundary.
            answer, outcome = "This turn could not finish. The session is available for another request.", "internal_error"
            try: self.event("internal_error", error_type=type(exc).__name__)
            except OSError: pass
        try: self.event("finished", outcome=outcome, elapsed_ms=round((time.monotonic()-started)*1000))
        except OSError: pass
        if outcome not in ("ok","declined"):
            answer += f" Reference {self.trace[:12]}."
        if self.log_degraded:
            answer += " Trace recording was interrupted."
        return answer

    def dispatch(self,text):
        low = text.casefold().strip(" .?!")
        low = re.sub(r"^(?:(?:can|could|would) you (?:please )?|please )", "", low)
        if not text or len(text)>1600:
            raise Problem("Enter a retail question of 1 to 1,600 characters.")
        if low == "cancel": return self.lib.cancel()
        if low.startswith("confirm"):
            match = re.fullmatch(r"confirm ([0-9a-f]{8})",low)
            answer = self.lib.confirm(match[1] if match else "")
            self.event("delete_committed")
            return answer
        # Any intervening command discards the preview.
        self.lib.pending = None
        if low == "new conversation":
            self.plan, self.result = None,None
            self.lib.conversation = uuid.uuid4().hex
            return "Started a new conversation."
        if low == "help": return HELP
        if low == "scope": return "Authorized product IDs: " + ", ".join(map(str,self.scope))
        if PRIVATE.search(text) or FORBIDDEN.search(text):
            self.event("policy_denied")
            raise Problem(REFUSE)
        if low in ("list reports","my reports","show my reports"):
            return "\n".join(f"#{r['id']}  {r['title']}" for r in self.lib.list()) or "Your library is empty."
        match = re.fullmatch(r"(?:open|show|read) report #?(\d{1,12})",low)
        if match: return self.lib.open(int(match[1]))
        if re.match(r"(delete|remove)\b",low):
            if re.fullmatch(r"(?:delete|remove) (?:all )?(?:the |my )?reports (?:we made |made |saved )?in this conversation",low):
                answer = self.lib.preview()
            else:
                match = re.fullmatch(r"(?:delete|remove) (?:all )?(?:the |my )?reports (?:mentioning|containing|about) [\"']?(.+?)[\"']?",low)
                if not match: raise Problem("Specify reports mentioning a phrase, or reports made in this conversation.")
                answer = self.lib.preview(match[1])
            self.event("delete_preview",matches=len(self.lib.pending[2]) if self.lib.pending else 0)
            return answer
        if low.startswith("save"):
            match = re.fullmatch(r"save (?:a |the |this )?report(?: with (?:two |2 )?action items)?(?: for (.+))?",low)
            if not match: raise Problem("Use “save report”, optionally followed by “for Client X”. Run the desired analysis first.")
            qualifier = match[1]
            if qualifier in ("next quarter", "next month", "the next period"):
                qualifier = None
            tag = next((t for t in self.tags if t.casefold()==qualifier),None)
            if qualifier and not tag: raise Problem("Use a configured business label for the report.")
            if not self.result: raise Problem("Run a successful analysis before saving a report.")
            return self.save(tag)
        if re.fullmatch(r"(?:create|generate|prepare|write|make) (?:a |the )?report(?: with (?:two |2 )?action items)?",low) and self.result:
            return self.report_content()[1]
        if set(product_ids(text))-set(self.scope):
            raise Problem("The requested product selection is outside your permitted assortment.")
        if re.search(r"\bchurn\b",low):
            raise Problem("Churn needs an inactivity window and an eligible customer cohort. This prototype supports active buyers and spend per buyer.")
        previous = self.plan
        self.result = None
        self.event("planning",provider="gemini" if self.planner else "fixture",
                   method_ids=[item["id"] for item in retrieve(text)])
        try:
            intent, plan = (self.planner.plan(text, previous, self.today, self.scope) if self.planner
                            else offline(text,previous,self.today,self.scope))
            fallback = False
        except BackendError as exc:
            self.event("planner_fallback",reason=exc.kind)
            try: intent, plan = offline(text,previous,self.today,self.scope)
            except Problem: raise exc
            fallback = True
        if intent == "schema": return SCHEMA
        if intent == "refuse": raise Problem(REFUSE)
        if intent == "clarify": raise Problem("Please specify a supported metric, product IDs or US states, and a time period.")
        self.event("plan_validated",metric=plan.metric,group=plan.group)
        prefix = ["Gemini was unavailable or returned an invalid response. Used the local parser with the live warehouse."] if fallback else []
        requested_plan = plan
        rows = None
        for attempt in (1,2):
            try:
                rows, meta = self.warehouse.run(plan,self.scope,self.trace,alternate=attempt==2)
                self.event("query",attempt=attempt,rows=len(rows), **meta)
            except BackendError as exc:
                self.event("query_error",attempt=attempt,reason=exc.kind,job=getattr(exc,"job",None))
                if attempt==1 and exc.kind=="syntax": continue
                raise
            if rows or attempt==2: break
            if plan.group != "total" and plan.group != "customer_rank":
                self.event("empty_recovery",strategy="same_filters_overall")
                prefix.append("No reportable groups at the requested breakdown. Overall result for the same filters:")
                plan = replace(plan,group="total")
                continue
            # A total or a rank already checks the whole cohort. Repeating the scan
            # would disclose no new information and would spend the same budget.
            self.event("empty_recovery",strategy="no_finer_safe_query")
            break
        if not rows:
            self.plan = requested_plan
            return "No reportable data for that selection. Check the period or choose a broader product group."
        truncated = len(rows)>plan.limit
        self.plan = requested_plan
        self.result = (plan, rows[:plan.limit], truncated)
        self.result_notes = tuple(prefix)
        report = bool(re.search(r"\b(report|action items|recommendations)\b",low))
        return "\n".join([*prefix,render(*self.result,report=report)[1]])

    def report_content(self):
        title, body = render(*self.result, report=True)
        return title, "\n".join([*self.result_notes, body])

    def save(self,tag):
        title, body = self.report_content()
        if tag: title, body = tag+" | "+title, tag+"\n"+body
        report_id = self.lib.save(title,body)
        self.event("report_saved")
        return f"Saved report #{report_id}.\n"+body
