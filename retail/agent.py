"""One bounded analysis turn, or one explicit report-library operation."""
from dataclasses import replace
from datetime import datetime, timezone
import json
import re
import time
import uuid
from typing import Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from .domain import BackendError, Plan, Problem, REFUSE, SCHEMA, validate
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

class TurnState(TypedDict, total=False):
    text: str
    command: str
    requested: dict
    effective: dict
    notes: list[str]
    attempt: int
    rows: list[dict]
    answer: str
    token: str


class Agent:
    def __init__(self, warehouse, planner, library, audit, today, scope, tags=("Client X","Client Y")):
        self.warehouse, self.planner, self.lib = warehouse, planner, library
        self.audit, self.today, self.scope, self.tags = audit, today, tuple(scope), tags
        self.plan, self.result = None, None
        self.seq = 0
        self.pending_thread = None
        self.checkpoints = InMemorySaver()
        graph = StateGraph(TurnState)
        graph.add_node("route", self.route)
        graph.add_node("library", self.library_command)
        graph.add_node("preview", self.preview)
        graph.add_node("approval", self.approval)
        graph.add_node("commit_delete", self.commit_delete)
        graph.add_node("plan_query", self.plan_query)
        graph.add_node("query", self.query)
        graph.add_node("render", self.render_answer)
        graph.add_edge(START, "route")
        graph.add_edge("library", END)
        graph.add_edge("commit_delete", END)
        graph.add_edge("render", END)
        self.graph = graph.compile(checkpointer=self.checkpoints, name="retail_analyst")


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
            # The graph may contain raw questions and confirmation codes. Only the
            # explicit, redacted audit events are eligible for external observation.
            with tracing_context(enabled=False):
                answer = self.run_graph(text.strip())
        except Problem as exc:
            answer, outcome = str(exc), "declined"
        except BackendError as exc:
            self.event("provider_error", reason=exc.kind, job=getattr(exc,"job",None))
            answer, outcome = ERRORS[exc.kind], exc.kind
            if exc.clarification is not None:
                answer += f" {exc.clarification}"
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

    def run_graph(self, text):
        command = re.sub(r"^(?:(?:can|could|would) you (?:please )?|please )", "",
                         text.casefold().strip(" .?!"))
        thread = self.pending_thread
        self.pending_thread = None
        if thread and (command == "cancel" or command.startswith("confirm")):
            # Only a new CLI turn can resume this particular agent's interrupt.
            graph_input = Command(resume=command if len(text) <= 1600 else "")
        else:
            if thread:
                self.checkpoints.delete_thread(thread)
            self.lib.pending = None
            thread = self.trace
            graph_input = {"text": text, "command": command}

        config = {"configurable": {"thread_id": thread}, "recursion_limit": 12}
        try:
            state = self.graph.invoke(graph_input, config=config, durability="exit")
            if state.get("__interrupt__"):
                self.pending_thread = thread
                return state["__interrupt__"][0].value
            return state["answer"]
        finally:
            if self.pending_thread is None:
                self.lib.pending = None
                self.checkpoints.delete_thread(thread)

    def route(self, state: TurnState) -> Command[Literal["library", "preview", "plan_query", "__end__"]]:
        text, cmd = state["text"], state["command"]
        if not text or len(text) > 1600:
            raise Problem("Enter a retail question of 1 to 1,600 characters.")
        if cmd.startswith("confirm"):
            raise Problem("Confirmation is invalid or expired. Request a new preview.")
        if cmd == "cancel":
            return Command(update={"answer": self.lib.cancel()}, goto=END)
        if cmd == "new conversation":
            self.plan, self.result = None, None
            self.lib.conversation = uuid.uuid4().hex
            return Command(update={"answer": "Started a new conversation."}, goto=END)
        if cmd == "help":
            return Command(update={"answer": HELP}, goto=END)
        if cmd == "scope":
            answer = "Authorized product IDs: " + ", ".join(map(str, self.scope))
            return Command(update={"answer": answer}, goto=END)
        if PRIVATE.search(text) or FORBIDDEN.search(text):
            self.result = None
            self.event("policy_denied")
            raise Problem(REFUSE)
        if re.match(r"(delete|remove)\b", cmd):
            return Command(goto="preview")
        if (cmd.startswith("save") or cmd in ("list reports", "my reports", "show my reports")
                or re.fullmatch(r"(?:open|show|read) report #?\d{1,12}", cmd)):
            return Command(goto="library")
        if self.result and re.fullmatch(
            r"(?:create|generate|prepare|write|make) (?:a |the )?report(?: with (?:two |2 )?action items)?", cmd
        ):
            return Command(update={"answer": self.report_content()[1]}, goto=END)
        if set(product_ids(text)) - set(self.scope):
            self.result = None
            raise Problem("The requested product selection is outside your permitted assortment.")
        if re.search(r"\bchurn\b", cmd):
            self.result = None
            raise Problem("Churn needs an inactivity window and an eligible customer cohort. This prototype supports active buyers and spend per buyer.")
        return Command(goto="plan_query")

    def library_command(self, state: TurnState):
        cmd = state["command"]
        if cmd in ("list reports", "my reports", "show my reports"):
            titles = [f"#{r['id']}  {r['title']}" for r in self.lib.list()]
            return {"answer": "\n".join(titles) or "Your library is empty."}
        match = re.fullmatch(r"(?:open|show|read) report #?(\d{1,12})", cmd)
        if match:
            return {"answer": self.lib.open(int(match[1]))}
        match = re.fullmatch(r"save (?:a |the |this )?report(?: with (?:two |2 )?action items)?(?: for (.+))?", cmd)
        if not match:
            raise Problem("Use “save report”, optionally followed by “for Client X”. Run the desired analysis first.")
        qualifier = match[1]
        if qualifier in ("next quarter", "next month", "the next period"):
            qualifier = None
        tag = next((t for t in self.tags if t.casefold() == qualifier), None)
        if qualifier and not tag:
            raise Problem("Use a configured business label for the report.")
        if not self.result:
            raise Problem("Run a successful analysis before saving a report.")
        return {"answer": self.save(tag)}

    def preview(self, state: TurnState) -> Command[Literal["approval", "__end__"]]:
        cmd = state["command"]
        if re.fullmatch(r"(?:delete|remove) (?:all )?(?:the |my )?reports (?:we made |made |saved )?in this conversation", cmd):
            answer = self.lib.preview()
        else:
            match = re.fullmatch(r"(?:delete|remove) (?:all )?(?:the |my )?reports (?:mentioning|containing|about) [\"']?(.+?)[\"']?", cmd)
            if not match:
                raise Problem("Specify reports mentioning a phrase, or reports made in this conversation.")
            answer = self.lib.preview(match[1])
        matches = len(self.lib.pending[2]) if self.lib.pending else 0
        self.event("delete_preview", matches=matches)
        return Command(update={"answer": answer}, goto="approval" if matches else END)

    def approval(self, state: TurnState) -> Command[Literal["commit_delete", "__end__"]]:
        # LangGraph re-enters this node on resume. Preview and writes each have
        # their own node so neither runs twice.
        reply = interrupt(state["answer"])
        if reply == "cancel":
            return Command(update={"answer": self.lib.cancel()}, goto=END)
        match = re.fullmatch(r"confirm ([0-9a-f]{8})", reply)
        if not match:
            raise Problem("Confirmation is invalid or expired. Request a new preview.")
        return Command(update={"token": match[1]}, goto="commit_delete")

    def commit_delete(self, state: TurnState):
        answer = self.lib.confirm(state["token"])
        self.event("delete_committed")
        return {"answer": answer}

    def interpret(self, text):
        args = (text, self.plan, self.today, self.scope)
        if self.planner is None:
            return (*offline(*args), [])
        try:
            return (*self.planner.plan(*args), [])
        except BackendError as exc:
            self.event("planner_fallback", reason=exc.kind)
            try:
                intent, plan = offline(*args)
            except Problem as clarification:
                raise BackendError(exc.kind, clarification=clarification) from exc
            return intent, plan, ["Gemini was unavailable or returned an invalid response. Used the local parser with the live warehouse."]

    def plan_query(self, state: TurnState) -> Command[Literal["query", "__end__"]]:
        text = state["text"]
        self.event("planning", provider="gemini" if self.planner else "fixture",
                   method_ids=[item["id"] for item in retrieve(text)])
        try:
            intent, plan, notes = self.interpret(text)
        except Exception:
            self.result = None
            raise
        if intent == "schema":
            return Command(update={"answer": SCHEMA}, goto=END)
        self.result = None
        if intent == "clarify":
            raise Problem("Please specify a supported metric, product IDs or US states, and a time period.")
        if intent != "query" or not isinstance(plan, Plan):
            raise Problem(REFUSE)
        plan = validate(plan.wire(), self.scope)
        self.event("plan_validated", metric=plan.metric, group=plan.group)
        return Command(update={"requested": plan.wire(), "effective": plan.wire(),
                               "notes": notes, "attempt": 1}, goto="query")

    def query(self, state: TurnState) -> Command[Literal["query", "render"]]:
        plan = Plan(**state["effective"])
        attempt = state["attempt"]
        try:
            rows, meta = self.warehouse.run(plan, self.scope, self.trace, alternate=attempt == 2)
        except BackendError as exc:
            self.event("query_error", attempt=attempt, reason=exc.kind, job=getattr(exc, "job", None))
            if attempt == 1 and exc.kind == "syntax":
                return Command(update={"attempt": 2}, goto="query")
            raise
        self.event("query", attempt=attempt, rows=len(rows), **meta)
        if not rows and attempt == 1:
            if plan.group not in ("total", "customer_rank"):
                self.event("empty_recovery", strategy="same_filters_overall")
                notes = [*state["notes"], "No reportable groups at the requested breakdown. Overall result for the same filters:"]
                return Command(update={"attempt": 2, "effective": replace(plan, group="total").wire(),
                                       "notes": notes}, goto="query")
            self.event("empty_recovery", strategy="no_finer_safe_query")
        return Command(update={"rows": rows}, goto="render")

    def render_answer(self, state: TurnState):
        self.plan = Plan(**state["requested"])
        rows = state["rows"]
        if not rows:
            return {"answer": "No reportable data for that selection. Check the period or choose a broader product group."}
        plan = Plan(**state["effective"])
        result = (plan, rows[:plan.limit], len(rows) > plan.limit)
        report = bool(re.search(r"\b(report|action items|recommendations)\b", state["command"]))
        answer = render(*result, report=report)[1]
        self.result = result
        self.result_notes = tuple(state["notes"])
        return {"answer": "\n".join([*self.result_notes, answer])}

    def report_content(self):
        title, body = render(*self.result, report=True)
        return title, "\n".join([*self.result_notes, body])

    def save(self,tag):
        title, body = self.report_content()
        if tag: title, body = tag+" | "+title, tag+"\n"+body
        report_id = self.lib.save(title,body)
        self.event("report_saved")
        return f"Saved report #{report_id}.\n"+body
