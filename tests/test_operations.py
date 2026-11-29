from contextlib import ExitStack
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from retail.agent import Agent, Audit
from retail.domain import Plan, Problem
from retail.planning import offline
from retail.reports import Library
from retail.warehouse import BigQueryWarehouse, LocalWarehouse

class OperationsTests(unittest.TestCase):
    def test_real_adapter_submits_parameters_and_cap(self):
        # Exercise the adapter using the documented SDK surface without issuing a job.
        # Provide import-time exception types for machines with the CLI-only dependencies.
        import sys
        import types
        api = types.ModuleType("google.api_core")
        api.exceptions = types.SimpleNamespace(DeadlineExceeded=type("DeadlineExceeded",(Exception,),{}),
                                              GoogleAPICallError=type("GoogleAPICallError",(Exception,),{}))
        adapter = object.__new__(BigQueryWarehouse)
        adapter.max_bytes = 1_000_000
        adapter.bq,adapter.client = MagicMock(),MagicMock()
        job = adapter.client.query.return_value
        job.result.return_value = [dict(revenue=1652, buyers=8, units=64, orders=48)]
        job.total_bytes_processed, job.total_bytes_billed = 1000, 10000
        plan = Plan("revenue","total","2025-01-01","2025-04-01")
        with patch.dict(sys.modules,{"google.api_core":api}):
            rows, meta = adapter.run(plan,(101,102),"safe")
        self.assertEqual(rows[0]["revenue"],1652)
        self.assertEqual(meta["billed_bytes"],10000)
        kwargs = adapter.bq.QueryJobConfig.call_args.kwargs
        self.assertEqual(kwargs["maximum_bytes_billed"],adapter.max_bytes)
        self.assertFalse(kwargs["use_legacy_sql"])
        self.assertEqual(adapter.client.query.call_args.kwargs["location"],"US")
        self.assertIsNone(adapter.client.query.call_args.kwargs["job_retry"])
        self.assertIsNone(job.result.call_args.kwargs["job_retry"])

    def test_mixed_order_stays_at_permitted_item_grain(self):
        wh=LocalWarehouse()
        self.addCleanup(wh.db.close)
        wh.db.execute("PRAGMA query_only=OFF")
        # Add an authorized and an unauthorized item to an existing authorized Q1 order.
        wh.db.executemany("INSERT INTO order_items VALUES(1,1,?,'Complete','2025-01-02',?)",
                          [(102,10),(201,1000)])
        wh.db.commit()
        wh.db.execute("PRAGMA query_only=ON")
        plan = Plan("revenue","total","2025-01-01","2025-04-01")
        rows,_ = wh.run(plan,(101,102),"safe")
        self.assertEqual((rows[0]["revenue"],rows[0]["orders"],rows[0]["units"]),(1662,48,65))

    def test_single_customer_never_returned(self):
        wh=LocalWarehouse()
        self.addCleanup(wh.db.close)
        p = Plan("revenue","total","2025-01-02","2025-01-03")
        self.assertEqual(wh.run(p,(101,102),"safe")[0],[])
        p = Plan("revenue","customer_rank","2025-01-02","2025-01-03")
        self.assertEqual(wh.run(p,(101,102),"safe")[0],[])

    def test_coarser_recovery_is_labelled_and_safe(self):
        with TemporaryDirectory() as temp, ExitStack() as stack:
            wh=LocalWarehouse()
            stack.callback(wh.db.close)
            # Two buyers per region leaves four in the total.
            wh.db.execute("PRAGMA query_only=OFF")
            wh.db.execute("DELETE FROM order_items WHERE user_id not in (1,2,5,6)")
            wh.db.commit()
            wh.db.execute("PRAGMA query_only=ON")
            lib=Library(Path(temp)/"store","alice",(101,),"session")
            stack.callback(lib.db.close)
            a=Agent(wh,None,lib,Audit(Path(temp)/"trace"),date(2025,7,1),(101,))
            msg=a.turn("revenue by state in Q1 2025")
            self.assertIn("Overall result for the same filters",msg)
            self.assertNotIn("California",msg)
            self.assertEqual(a.plan.group,"state")
            log=[json.loads(line) for line in (Path(temp)/"trace").read_text().splitlines()]
            self.assertEqual(sum(e["stage"]=="query" for e in log),2)

    def test_calendar_boundaries(self):
        for q,start,end in [
            ("revenue in March 2025","2025-03-01","2025-04-01"),
            ("revenue last quarter","2024-10-01","2025-01-01"),
            ("revenue from 2024-02-01 through 2024-02-29","2024-02-01","2024-03-01")]:
            _,p=offline(q,None,date(2025,1,1),(101,))
            self.assertEqual((p.start,p.end),(start,end))

    def test_live_acl_uses_kernel_login_and_fails_closed(self):
        from retail.__main__ import read_scope
        from click import ClickException
        with patch("pathlib.Path.lstat") as stat, patch("pathlib.Path.read_text") as read:
            stat.return_value.st_uid=0
            stat.return_value.st_mode=0o100644
            read.return_value='{"alex":[101,102]}'
            self.assertEqual(read_scope("alex"),[101,102])
            with self.assertRaises(ClickException): read_scope("blair")
            stat.return_value.st_mode=0o100666
            with self.assertRaises(ClickException): read_scope("alex")
