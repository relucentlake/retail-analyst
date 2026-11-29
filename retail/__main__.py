from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import pwd
import stat
import uuid

import click

from .agent import Agent, Audit
from .planning import Gemini
from .reports import Library
from .warehouse import BigQueryWarehouse, LocalWarehouse

def read_scope(owner):
    try:
        access_file = Path("/etc/retail-analyst/access.json")
        for entry in (access_file, *access_file.parents):
            info = entry.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                raise ValueError("unsafe entitlement file")
        scope = json.loads(access_file.read_text())[owner]
        if not isinstance(scope,list) or not 1<=len(scope)<=100 or not all(type(p) is int and p>0 for p in scope):
            raise ValueError()
    except (OSError,TypeError,KeyError,ValueError):
        raise click.ClickException("No valid product entitlement for this OS login.")
    return sorted(set(scope))

@click.command()
@click.option("--mode", type=click.Choice(["demo","live"]), default="demo", show_default=True)
@click.option("--demo-user", type=click.Choice(["alex","blair"]), help="Fixture identity, available in demo mode.")
@click.option("--state-dir", type=click.Path(path_type=Path), default=Path(".retail-state"), show_default=True)
def main(mode, demo_user, state_dir):
    """Ask a retail question, then explore the result in the same conversation."""
    os.umask(0o077)
    if mode=="live":
        if demo_user: raise click.ClickException("Demo identities are available only in demo mode.")
        project, key = os.getenv("GOOGLE_CLOUD_PROJECT"), os.getenv("GEMINI_API_KEY")
        if not project or not key: raise click.ClickException("Set GOOGLE_CLOUD_PROJECT and GEMINI_API_KEY, and configure Application Default Credentials.")
        owner = pwd.getpwuid(os.getuid()).pw_name
        scope = read_scope(owner)
        try:
            cap = int(os.getenv("RETAIL_MAX_BYTES", "100000000"))
            if not 1 <= cap <= 1_000_000_000:
                raise ValueError("out-of-range scan cap")
            warehouse = BigQueryWarehouse(project, max_bytes=cap)
            planner = Gemini(key, os.getenv("GEMINI_MODEL","gemini-3.5-flash-lite"))
        except Exception:
            raise click.ClickException("Could not initialize cloud access. Check dependencies, ADC and model configuration.")
        today = datetime.now(timezone.utc).date()
    else:
        owner = demo_user or "alex"
        scope = [101,102] if owner=="alex" else [201]
        planner, warehouse, today = None, LocalWarehouse(), date(2025,7,15)
    state_dir = state_dir / mode
    state_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
    lib = Library(state_dir/"reports.sqlite",owner,scope,uuid.uuid4().hex)
    agent = Agent(warehouse,planner,lib,Audit(state_dir/"trace.jsonl"),today,scope)
    source = "synthetic fixture · clock 2025-07-15" if mode=="demo" else "Gemini + BigQuery · UTC"
    click.echo(f"Retail Analyst | {source}\n{owner} · authorized product IDs: {', '.join(map(str,scope))}\nType help for examples or exit to finish.")
    try:
        while True:
            try: text = click.prompt("you",prompt_suffix="> ")
            except (click.Abort,EOFError,KeyboardInterrupt): break
            if text.strip().lower() in ("exit","quit"): break
            if mode == "live" and read_scope(owner) != scope:
                raise click.ClickException("Product permissions changed. Restart the session to load the new scope.")
            click.echo(agent.turn(text))
    finally:
        lib.db.close()
        warehouse.close()

if __name__=="__main__":
    main()
