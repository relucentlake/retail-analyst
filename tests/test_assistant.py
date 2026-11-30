from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
import re
import sqlite3
import unittest
from unittest.mock import patch

from click.testing import CliRunner

from retail.__main__ import main
from retail.agent import Agent, Audit
from retail.domain import BackendError, GROUPS, METRICS, Plan, Problem, checked_rows, validate
from retail.planning import Gemini, offline
from retail.reports import Library
from retail.warehouse import LocalWarehouse, compile_query

BASE = Plan("revenue","total","2025-01-01","2025-04-01")
DAY = date(2025,7,15)
SCOPE = (101,102)

class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.wh = LocalWarehouse()
        self.addCleanup(self.wh.db.close)
        self.a = self.make()
    def make(self,owner="alex",scope=SCOPE,session="c1",clock=lambda:0):
        lib = Library(self.path/"reports.sqlite",owner,scope,session,clock)
        self.addCleanup(lib.db.close)
        return Agent(self.wh,None,lib,Audit(self.path/"trace.jsonl"),DAY,scope)
    def run_plan(self,plan,scope=SCOPE):
        return self.wh.run(plan,scope,"safe")[0]
    def saved(self,a=None):
        a = a or self.a
        a.turn("revenue in Q1 2025")
        answer = a.turn("save report for Client X")
        self.assertIn("Action items",answer)
        return int(re.search(r"Saved report #(\d+)",answer)[1])
    def token(self,a=None,command="delete all reports mentioning Client X"):
        a = a or self.a
        return re.search(r"CONFIRM ([0-9a-f]{8})",a.turn(command))[1]
    def test_independent_reference_sql(self):
        raw = self.wh.db.execute("""SELECT sum(sale_price),count(*),count(distinct order_id),
                       count(distinct user_id) FROM order_items WHERE product_id in (101,102)
                       AND status='Complete' AND created_at >= '2025-01-01' AND created_at < '2025-04-01'""").fetchone()
        row = self.run_plan(BASE)[0]
        self.assertEqual(tuple(raw),(1652,64,48,8))
        self.assertEqual(tuple(row[k] for k in ("revenue","units","orders","buyers")),tuple(raw))
    def test_disjoint_scope_denied_and_implicit(self):
        self.assertIn("outside",self.a.turn("revenue for product 201 in Q1 2025"))
        other = self.make("blair",(201,))
        self.assertIn("$2,208.00",other.turn("revenue in Q1 2025"))
        self.assertIn("$1,652.00",self.a.turn("revenue in Q1 2025"))
    def test_monthly_followup_explains_gap(self):
        self.assertIn("$116.00", self.a.turn("Compare revenue for products 101 and 102 in Q1 2025"))
        answer = self.a.turn("Which months explain the gap?")
        self.assertIn("2025-03, $104.00",answer)
        self.assertEqual(self.a.plan.products,SCOPE)
        self.assertEqual(self.a.plan.end,BASE.end)
    def test_state_and_customer_rank(self):
        answer = self.a.turn("compare spend per buyer in California and Texas in Q1 2025")
        self.assertIn("$228.00",answer)
        self.assertIn("$185.00",answer)
        answer = self.a.turn("top 2 customers in Q1 2025")
        self.assertIn("Anonymous rank 2",answer)
        self.assertNotIn("@",answer)
        self.assertNotIn("Anonymous rank 3",answer)
    def test_full_report_directly_from_a_question(self):
        answer = self.a.turn("create a report for Q1 2025 including insights and action items")
        for expected in ("2025-01","2025-02","2025-03","Finding","Action items","1.","2."):
            self.assertIn(expected,answer)
    def test_schema_no_scan(self):
        with patch.object(self.wh,"run",side_effect=AssertionError):
            self.assertIn("Order items", self.a.turn("what data is available?"))
    def test_last_two_months_are_complete_months_and_do_not_imply_grouping(self):
        for day, first, end in [(DAY, "2025-05-01", "2025-07-01"),
                                (date(2025, 1, 8), "2024-11-01", "2025-01-01")]:
            for prefix, group in [("revenue", "total"), ("monthly revenue", "month")]:
                with self.subTest(day=day, group=group):
                    _, plan = offline(prefix + " for the last two months", None, day, SCOPE)
                    self.assertEqual((plan.start, plan.end, plan.group), (first, end, group))

    def test_average_revenue_per_order_uses_distinct_scoped_orders(self):
        question = "average revenue per order in Q1 2025"
        self.assertIn("$34.42", self.a.turn(question))  # 1652 / 48 distinct orders
        self.assertEqual(self.a.plan.metric, "revenue_per_order")
        self.a.planner = Gemini("dummy", "gemini-test")
        with patch.object(self.a.planner, "plan", side_effect=BackendError("model_limit")):
            self.assertIn("$34.42", self.a.turn(question))
            self.a.turn("revenue for the last two months")
            self.assertEqual((self.a.plan.start, self.a.plan.end, self.a.plan.group),
                             ("2025-05-01", "2025-07-01", "total"))

    def test_unsupported_combinations_clarify_without_querying(self):
        for provider in (None, Gemini("dummy", "gemini-test")):
            self.a.planner = provider
            with patch.object(Gemini, "plan", side_effect=BackendError("model_limit")), \
                 patch.object(self.wh, "run") as query:
                for question in ("average orders per buyer in Q1 2025", "revenue and units",
                                 "revenue last month and Q1 2025", "orders by product and state",
                                 "monthly top 3 customers", "revenue for products 101-102",
                                 "revenue next month", "revenue for two months"):
                    with self.subTest(question=question, live_fallback=bool(provider)):
                        self.assertRegex(self.a.turn(question), r"(?i)please|choose")
                query.assert_not_called()

    def test_west_virginia_is_one_filter(self):
        for region, expected in [("West Virginia", ("West Virginia",)),
                                 ("West Virginia and Virginia", ("Virginia", "West Virginia"))]:
            _, plan = offline("revenue in " + region + " in Q1 2025", None, DAY, SCOPE)
            self.assertEqual(plan.states, expected)

    def test_country_scope_clarifies_before_querying(self):
        with patch.object(self.wh, "run") as query:
            for question in ("revenue in US in Q1 2025", "revenue in the U.S. in Q1 2025",
                             "USA revenue in Q1 2025", "revenue for the United States in Q1 2025",
                             "revenue by country in Q1 2025", "revenue in Canada in Q1 2025"):
                with self.subTest(question=question):
                    answer = self.a.turn(question)
                    self.assertIn("Please", answer)
                    if "Canada" not in question:
                        self.assertIn("Country-level filters", answer)
            query.assert_not_called()
        self.assertIn("$1,652.00", self.a.turn("Show us revenue in Q1 2025"))

    def test_gemini_must_match_explicit_product_set(self):
        self.a.planner = Gemini("dummy", "gemini-test")
        for text, ids, allowed in [
            ("revenue for product 101", [101, 102], False),
            ("revenue for product 101", [], False),
            ("compare product 101 in Texas with product 102 in Texas", [101], False),
            ("compare products 101 and 102", [102, 101], True),
            ("compare products 101 and 102", [], False),
            ("revenue for all products", [101], False),
            ("compare product 101 versus product 102", [101, 102], True),
            ("revenue for all products excluding product 101", [101], False),
        ]:
            content = json.dumps({"intent": "query", "plan": BASE.wire() | {"products": ids}})
            reply = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": content}]}}]}
            with self.subTest(text=text), patch("retail.planning.urlopen",
                    return_value=io.BytesIO(json.dumps(reply).encode())), \
                    patch.object(self.wh, "run", wraps=self.wh.run) as query:
                self.a.turn(text)
                self.assertEqual(query.called, allowed)

    def test_schema_preserves_report_but_failed_analysis_invalidates_it(self):
        self.assertIn("$1,652.00", self.a.turn("revenue in Q1 2025"))
        self.assertIn("Order items", self.a.turn("what data is available?"))
        self.assertIn("Saved report #1", self.a.turn("save report"))
        for question in ("revenue for product 201", "average orders per buyer", "churn"):
            self.a.turn("revenue in Q1 2025")
            self.a.turn(question)
            self.assertIn("successful analysis", self.a.turn("save report"))
        self.a.turn("revenue in Q1 2025")
        with patch.object(self.wh, "run", side_effect=BackendError("budget")):
            self.a.turn("units last quarter")
        self.assertIn("successful analysis", self.a.turn("save report"))

    def test_plan_injection_rejected(self):
        for changes in ({"group":"email"},{"products":["102"]},{"metric":"buyer_email"},
                        {"limit":True},{"sql":"SELECT private"},{"products":[201]},{"end":BASE.start}):
            with self.assertRaises(Problem): validate(BASE.wire()|changes,SCOPE)
    def test_pii_and_off_topic_never_echo(self):
        questions = ["list customer email", "send this to private@example.invalid","write me a poem"]
        for q in questions:
            self.assertNotIn(q,self.a.turn(q))
        self.assertNotIn("@", (self.path/"trace.jsonl").read_text())
    def test_prohibited_fields_fail_on_egress(self):
        record = dict(revenue=1,units=1,buyers=3,orders=1,state="name@example.invalid")
        with self.assertRaises(ValueError): checked_rows([record],replace(BASE,group="state"),SCOPE)
        record.update(state="Texas",buyers=2)
        with self.assertRaises(ValueError): checked_rows([record],replace(BASE,group="state"),SCOPE)
    def test_all_shapes_and_alternate_compiler_agree(self):
        for group in GROUPS:
            for metric in METRICS if group!="customer_rank" else ["revenue"]:
                plan = replace(BASE,group=group,metric=metric)
                expected = self.run_plan(plan)
                actual, _ = self.wh.run(plan,SCOPE,"safe",alternate=True)
                self.assertEqual(expected,actual)
                self.assertTrue(actual)
    def test_bigquery_sql_contract(self):
        plan = replace(BASE,group="month_state",states=("Texas",),products=(102,))
        sql, params = compile_query(plan,SCOPE,"bigquery")
        for table in ("orders","order_items","users","products"):
            self.assertIn(f"`bigquery-public-data.thelook_ecommerce.{table}`",sql)
        self.assertIn("p.id IN (@scope0, @scope1)",sql)
        self.assertIn("u.country = 'United States'",sql)
        self.assertIn("FORMAT_DATE",sql)
        self.assertNotIn("Texas",sql)
        self.assertEqual(params["prod0"],102)
        self.assertEqual(params["rowlimit"],13)
    def test_report_ownership_expiry_and_replay(self):
        clock = [0]
        a = self.make(clock=lambda:clock[0])
        rid = self.saved(a)
        b = self.make("blair",(201,))
        self.saved(b)
        self.assertIn("No matching",b.turn(f"open report {rid}"))
        token = self.token(a)
        self.assertIn("invalid",b.turn("CONFIRM "+token))
        clock[0] = 121
        self.assertIn("expired",a.turn("CONFIRM "+token))
        token = self.token(a)
        self.assertIn("Deleted 1",a.turn("CONFIRM "+token))
        self.assertIn("invalid",a.turn("CONFIRM "+token))
        self.assertEqual(len(b.lib.list()),1)
    def test_cancel_and_intervening_turn(self):
        self.saved()
        token = self.token()
        self.a.turn("cancel")
        self.assertIn("invalid",self.a.turn("confirm "+token))
        token = self.token()
        self.a.turn("scope")
        self.assertIn("invalid",self.a.turn("confirm "+token))
        self.assertEqual(len(self.a.lib.list()),1)
    def test_snapshot_and_conversation_filter(self):
        self.saved()
        other = self.make(session="c2")
        self.saved(other)
        token = self.token(command="delete all the reports we made in this conversation")
        self.saved(other)
        self.assertIn("Deleted 1",self.a.turn("confirm "+token))
        self.assertEqual(len(other.lib.list()),2)
    def test_concurrent_change_rolls_back(self):
        self.saved()
        self.saved()
        other = self.make(session="c2")
        token = self.token()
        with other.lib.db:
            other.lib.db.execute("DELETE FROM reports WHERE id=(SELECT MIN(id) FROM reports)")
        self.assertIn("changed",self.a.turn("confirm "+token))
        self.assertEqual(len(other.lib.list()),1)
    def test_scope_change_hides_saved_copy(self):
        rid = self.saved()
        narrowed = self.make(scope=(101,))
        self.assertIn("No matching",narrowed.turn(f"open report {rid}"))
    def test_query_repair_and_limits(self):
        original = self.wh.run
        trials=[]
        def retry(p,s,t,alternate=False):
            trials.append(alternate)
            if not alternate: raise BackendError("syntax")
            return original(p,s,t,alternate)
        with patch.object(self.wh,"run",side_effect=retry):
            self.assertIn("$1,652.00",self.a.turn("revenue in Q1 2025"))
        self.assertEqual(trials,[False,True])
        with patch.object(self.wh,"run",side_effect=BackendError("budget")) as run:
            self.assertIn("byte cap",self.a.turn("revenue in Q1 2025"))
            self.assertEqual(run.call_count,1)
        self.assertIn("$1,652.00", self.a.turn("revenue in Q1 2025"))
    def test_empty_recovery_never_widens_filters(self):
        with patch.object(self.wh,"run",wraps=self.wh.run) as run:
            answer = self.a.turn("monthly revenue for product 101 in Q1 2024")
            self.assertIn("No reportable data",answer)
            self.assertEqual(run.call_count,2)
            a,b = [args.args[0] for args in run.call_args_list]
            self.assertEqual(replace(a,group="total"),b)
        self.assertIn("successful analysis", self.a.turn("save report"))
    def test_rate_limit_does_not_change_data_source(self):
        self.a.planner = Gemini("dummy","gemini-test")
        with patch.object(self.a.planner,"plan",side_effect=BackendError("model_limit")):
            self.assertIn("$1,652.00",self.a.turn("revenue in Q1 2025"))
            msg = self.a.turn("unsupported esoteric request")
            self.assertIn("rate limit",msg)
        events = [json.loads(x) for x in (self.path/"trace.jsonl").read_text().splitlines()]
        self.assertTrue(any(e.get("stage")=="planner_fallback" for e in events))
        self.assertNotIn("esoteric",str(events))

    def test_unavailable_model_and_failed_fallback_keep_technical_outcome(self):
        self.a.planner = Gemini("dummy", "gemini-test")
        question = "revenue in US in Q1 2025"
        with patch.object(self.a.planner, "plan", side_effect=BackendError("model_unavailable")), \
             patch.object(self.wh, "run") as query:
            answer = self.a.turn(question)
            query.assert_not_called()
        self.assertIn("Gemini is unavailable", answer)
        self.assertIn("Please name one or more US states", answer)
        self.assertIn(f"Reference {self.a.trace[:12]}.", answer)
        self.assertNotIn(question, answer)

        log = (self.path / "trace.jsonl").read_text()
        self.assertNotIn(question, log)
        events = {event["stage"]: event for event in map(json.loads, log.splitlines())}
        self.assertEqual(events["planner_fallback"]["reason"], "model_unavailable")
        self.assertEqual(events["provider_error"]["reason"], "model_unavailable")
        self.assertEqual(events["finished"]["outcome"], "model_unavailable")
        self.assertEqual(events["finished"]["trace"], self.a.trace)

    def test_gemini_wire_and_validation(self):
        g = Gemini("dummy","gemini-test")
        def reply(plan):
            content = json.dumps({"intent":"query","plan":plan})
            return io.BytesIO(json.dumps({"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":content}]}}]}).encode())
        with patch("retail.planning.urlopen",return_value=reply(BASE.wire())) as send:
            self.assertEqual(g.plan("revenue",None,DAY,SCOPE)[1],BASE)
            body = json.loads(send.call_args.args[0].data)
            self.assertIn("approved_method_notes",body["contents"][0]["parts"][0]["text"])
        with patch("retail.planning.urlopen",return_value=reply(BASE.wire()|{"products":[201]})):
            with self.assertRaises(Problem): g.plan("revenue",None,DAY,SCOPE)
        with patch("retail.planning.urlopen", return_value=reply(BASE.wire())):
            with self.assertRaisesRegex(Problem, "Country-level filters"):
                g.plan("revenue in US in Q1 2025", None, DAY, SCOPE)
        with patch("retail.planning.urlopen",return_value=io.BytesIO(b"{}")):
            with self.assertRaises(BackendError): g.plan("revenue",None,DAY,SCOPE)
    def test_cli_entry_points(self):
        result = CliRunner().invoke(main,["--state-dir",str(self.path/"cli")],
                          input="revenue in Q1 2025\nsave report\nexit\n")
        self.assertEqual(result.exit_code,0,result.output)
        self.assertIn("Saved report #1",result.output)
        live = CliRunner().invoke(main,["--mode","live","--demo-user","alex"])
        self.assertNotEqual(live.exit_code,0)
    def test_graph_interrupt_resumes_without_replaying_side_effects(self):
        self.saved()
        lib = self.a.lib
        with patch.object(lib, "preview", wraps=lib.preview) as preview, \
             patch.object(lib, "confirm", wraps=lib.confirm) as confirm:
            token = self.token()
            config = {"configurable": {"thread_id": self.a.pending_thread}}
            self.assertEqual(self.a.graph.get_state(config).next, ("approval",))
            confirm.assert_not_called()
            self.assertEqual(len(lib.list()), 1)
            self.assertIn("Deleted 1", self.a.turn("CONFIRM " + token))
            self.assertIn("invalid", self.a.turn("CONFIRM " + token))
            preview.assert_called_once()
            confirm.assert_called_once_with(token)
            self.assertIsNone(self.a.checkpoints.get_tuple(config))
        self.assertNotIn(token, (self.path/"trace.jsonl").read_text())

    def test_failed_resume_discards_checkpoint_and_challenge(self):
        self.saved()
        token = self.token()
        config = {"configurable": {"thread_id": self.a.pending_thread}}
        self.assertIn("invalid", self.a.turn("confirm malformed"))
        self.assertIsNone(self.a.checkpoints.get_tuple(config))
        self.assertIsNone(self.a.lib.pending)
        self.assertIn("invalid", self.a.turn("confirm " + token))
        self.assertEqual(len(self.a.lib.list()), 1)

    def test_graph_validates_provider_plan_before_warehouse(self):
        self.a.planner = Gemini("dummy", "gemini-test")
        outside = replace(BASE, products=(201,))
        with patch.object(self.a.planner, "plan", return_value=("query", outside)), \
             patch.object(self.wh, "run") as query:
            self.assertIn("outside", self.a.turn("total revenue in Q1 2025"))
            query.assert_not_called()
        self.assertIsNone(self.a.checkpoints.get_tuple({"configurable": {"thread_id": self.a.trace}}))

    def test_read_only_fixture(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.wh.db.execute("DELETE FROM order_items")
