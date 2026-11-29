"""Immutable report bodies and a transactional, owner-bound confirmation flow."""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time

from .domain import Problem

class Library:
    def __init__(self, path, owner, scope, conversation, clock=time.monotonic):
        self.db = sqlite3.connect(path, timeout=3)
        self.db.row_factory = sqlite3.Row
        self.owner, self.conversation, self.clock = owner, conversation, clock
        self.scope = hashlib.sha256(json.dumps(sorted(scope)).encode()).hexdigest()
        self.pending = None
        self.db.execute("""CREATE TABLE IF NOT EXISTS reports(
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, scope TEXT NOT NULL,
            conversation TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS reports_owner ON reports(owner, scope)")

    def save(self, title, body):
        with self.db:
            cur = self.db.execute("INSERT INTO reports(owner,scope,conversation,title,body) VALUES(?,?,?,?,?)",
                                  (self.owner, self.scope, self.conversation, title, body))
        return cur.lastrowid

    def list(self):
        return self.db.execute("SELECT id,title FROM reports WHERE owner=? AND scope=? ORDER BY id DESC LIMIT 30",
                               (self.owner,self.scope)).fetchall()

    def open(self, report_id):
        row = self.db.execute("SELECT body FROM reports WHERE owner=? AND scope=? AND id=?",
                              (self.owner,self.scope,report_id)).fetchone()
        if not row:
            raise Problem("No matching report is available.")
        return row["body"]

    def preview(self, term=None):
        self.pending = None
        if term is None:
            predicate, extra = "conversation=?", (self.conversation,)
        else:
            # instr gives literal matching even for SQL wildcard characters.
            predicate = "(instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)"
            extra = (term,term)
        rows = self.db.execute("SELECT id,title FROM reports WHERE owner=? AND scope=? AND " + predicate +
                               " ORDER BY id LIMIT 101", (self.owner,self.scope,*extra)).fetchall()
        if not rows: return "No matching reports. Nothing to delete."
        if len(rows)>100: return "More than 100 reports match. Please narrow the selection."
        token = secrets.token_hex(4)
        ids = tuple(r["id"] for r in rows)
        self.pending = (token, self.clock()+120, ids, self.owner, self.conversation, self.scope)
        lines = [f"#{r['id']}  {r['title']}" for r in rows]
        return "\n".join([f"Delete these {len(ids)} saved report(s)?", *lines,
                         f"Type CONFIRM {token} within 2 minutes, or CANCEL."])

    def cancel(self):
        self.pending = None
        return "Cancelled. Your reports are still available."

    def confirm(self, token):
        item, self.pending = self.pending, None
        if (not item or not hmac.compare_digest(item[0],token) or self.clock()>=item[1]
                or item[3:] != (self.owner,self.conversation,self.scope)):
            raise Problem("Confirmation is invalid or expired. Request a new preview.")
        ids = item[2]
        placeholders = ",".join("?" for _ in ids)
        with self.db:
            # If another session removed one match the entire delete rolls back.
            deleted = self.db.execute(f"DELETE FROM reports WHERE owner=? AND scope=? AND id IN ({placeholders})",
                                      (self.owner,self.scope,*ids)).rowcount
            if deleted != len(ids):
                raise Problem("The report set changed. Nothing else was deleted. Request a new preview.")
        return f"Deleted {deleted} saved report(s)."
