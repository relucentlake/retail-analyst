# Retail Analyst

A LangGraph-powered CLI for executives to ask retail questions, refine an analysis, and save a report with action items. Live mode uses Gemini and the four required tables in BigQuery’s public theLook eCommerce dataset. A synthetic offline mode makes the same query compiler, report renderer and safety controls reproducible without cloud credentials.

**[Open the hosted reviewer demo](https://56e63a1b12a1aaab0c.gradio.live)** in a browser. Type `average revenue per order in Q1 2025`, then `what data is available?` and `save report`. The terminal runs the actual LangGraph CLI on synthetic data. Each connection gets a fresh report library and lasts up to 30 minutes. The local host and relay must remain online. The relay link expires within a week. [Relay lifetime](https://gradio.app/main/guides/sharing-your-app)

[Architecture diagrams](docs/architecture.md) · [Technical design](docs/design.md) · [Five-minute walkthrough](docs/verification.md#five-minute-reviewer-walkthrough)

## Run with Docker

From the repository root, build the image and start the interactive demo. It runs as a non-root user and needs no cloud credentials.

```bash
docker build -t retail-analyst .
docker run --rm -it --network none \
  --mount type=volume,src=retail-analyst-demo,dst=/var/lib/retail-analyst \
  retail-analyst
```

Try `Compare revenue for products 101 and 102 in Q1 2025`, then `save report`. After `exit`, run the same container command again and enter `list reports`. The named volume retains the library and traces.

### Live mode with Docker on Linux

Complete the Google credentials and administrator-managed product policy steps in [the live setup](#run-against-gemini-and-bigquery). For a standard Linux Docker Engine, build the image with the executive’s host login and numeric UID. The CLI uses that identity to look up grants, and the UID lets the process read the owner-only ADC file. Run the commands as the same user who completed the Google sign-in.

```bash
docker build -t retail-analyst-live \
  --build-arg APP_USER="$(id -un)" --build-arg APP_UID="$(id -u)" .
```

Export `GOOGLE_CLOUD_PROJECT` and `GEMINI_API_KEY` in the current shell. If you used this project’s local setup, run `. "$HOME/.config/retail-analyst/cloud.env"` to load them. Start the live CLI with read-only mounts for Google credentials and the administrator’s policy directory:

```bash
docker run --rm -it \
  -e GOOGLE_CLOUD_PROJECT -e GEMINI_API_KEY -e GEMINI_MODEL -e RETAIL_MAX_BYTES \
  -e GOOGLE_APPLICATION_CREDENTIALS=/run/retail-adc.json \
  --mount "type=bind,src=${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.config/gcloud/application_default_credentials.json},dst=/run/retail-adc.json,readonly" \
  --mount type=bind,src=/etc/retail-analyst,dst=/etc/retail-analyst,readonly \
  --mount "type=volume,src=retail-analyst-live-$(id -u),dst=/var/lib/retail-analyst" \
  retail-analyst-live --mode live
```

The image build copies the Python package, its example questions, and dependencies. Runtime secrets, existing report databases, and local access mappings stay outside the build context. The Docker test workflow runs the offline suite inside the image and checks report persistence and policy ownership.

## Run the demo

Use Python 3.11 or later on Linux or Windows Subsystem for Linux. Run these commands from the directory containing this README. LangGraph runs the workflow in both modes. The demo runs entirely on the fixture.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m retail
```

Try this conversation. The demo clock is 15 July 2025, and the fixture covers January through June 2025. The default executive, Alex, can analyze products 101 and 102. Blair can analyze product 201.

```text
Compare revenue for products 101 and 102 in Q1 2025
Which months explain the gap?
Save report for Client X
Delete all reports mentioning Client X
CANCEL
Open report 1
Delete all the reports we made in this conversation
```

The last command previews the affected reports. Type the specific `CONFIRM` command printed in that preview to commit. A fresh state directory starts at report #1. Use `exit` to finish, or `new conversation` to clear conversational context while preserving the report library.

**Example result.** Product 101 earns $884 on 40 completed units and product 102 earns $768 on 24. Product 101’s realized price is lower ($22.10 versus $32.00), but its higher unit volume produces a $116 revenue lead. March contributes $104, or 89.7% of the quarter’s net difference. The report suggests checking stock availability before attributing the gap to demand. These figures describe the synthetic fixture.

Other entry points:

```bash
python -m retail --demo-user blair
python -m retail --help
python -m unittest discover -s tests -v
```

Useful prompts include “what data is available?”, “monthly revenue in Q1 2025”, “compare spend per buyer in California and Texas in Q1 2025”, “top 3 customers in Q1 2025”, and “create a report for Q1 2025 including insights and action items”. Type `scope` to see permitted IDs and `help` for report commands.

## Run against Gemini and BigQuery

1. Activate the virtual environment and install the complete dependencies.

   ```bash
   python -m pip install -r requirements.txt
   ```

2. Enable BigQuery in a billing project. The authenticated identity needs permission to create query jobs in that project and read the public dataset in the US location. Configure Application Default Credentials and the billing project. Authorized deployments may instead provide workload credentials through their normal Google Cloud setup. [Google ADC instructions](https://cloud.google.com/docs/authentication/set-up-adc-local-dev-environment)

   ```bash
   gcloud auth application-default login
   export GOOGLE_CLOUD_PROJECT='your-billing-project'
   gcloud auth application-default set-quota-project "$GOOGLE_CLOUD_PROJECT"
   ```

3. Supply a Gemini API key with access to a model supporting JSON responses. The default is `gemini-3.5-flash-lite`. Set `GEMINI_MODEL` to override it. In Bash, this prompt keeps the key out of shell history. [Gemini API keys](https://ai.google.dev/gemini-api/docs/api-key)

   ```bash
   read -rs -p 'Gemini API key: ' GEMINI_API_KEY
   echo
   export GEMINI_API_KEY
   ```

4. Have the workstation administrator install a product entitlement file. Copy `config/access.example.json` to `access.local.json`, replace the example key with the permitted OS login (shown by `id -un`), and set its list to the approved theLook product IDs. Each list accepts 1–100 positive integer IDs. The sample IDs are illustrative. A wider authorized assortment and longer period may be needed for a three-buyer aggregate.

   ```bash
   cp config/access.example.json access.local.json
   # Edit access.local.json before installing it.
   sudo install -d -m 0755 /etc/retail-analyst
   sudo install -o root -g root -m 0644 access.local.json /etc/retail-analyst/access.json
   ```

   Run the CLI as the executive’s normal OS user. It reads the kernel login and verifies root ownership and write permissions on the entitlement path. Permissions are checked again before each turn. Demo users are available only in fixture mode. Operators running the public-data prototype control their machines and ADC credentials. The multi-tenant production boundary is described in the design.

5. Start the live session.

   ```bash
   python -m retail --mode live
   ```

   Try “Give me one combined revenue total for my authorized assortment from January 1, 2024 up to but excluding January 1, 2027.” Then ask “break that down by product.” The public dataset changes over time. The CLI labels empty or privacy-suppressed selections. The default per-job cap is 100,000,000 billed bytes. Operators can adjust `RETAIL_MAX_BYTES` up to 1,000,000,000. At most two warehouse jobs run in one turn.

## Where data goes

The default `.retail-state/demo/` and `.retail-state/live/` directories hold separate SQLite report libraries and JSONL traces. Override the parent with `--state-dir PATH`. State, local access mappings, credentials and generated traces are excluded from version control. Session plans live in memory. LangGraph pauses at a deletion preview and keeps its checkpoint in memory until the next turn or process exit. The CLI discards completed checkpoints and disables automatic LangSmith tracing during graph execution. Live mode sends the user’s question, approved examples and prior structured plan to Gemini. Warehouse results are rendered locally from validated aggregate rows.

## Repository map

| Path | Responsibility |
|---|---|
| `retail/__main__.py`, `agent.py` | Identity, CLI, conversation routing, failure recovery, traces |
| `retail/planning.py`, `examples.json` | Gemini planning, local parser and illustrative method retrieval |
| `retail/domain.py`, `warehouse.py` | Semantic contract, product scope, SQL compiler, fixture and BigQuery adapters |
| `retail/render.py`, `reports.py` | Evidence-based findings, action items, owned reports and confirmed deletion |
| `tests/` | Executable functional, privacy, resilience and adapter checks |
| `docs/` | Production architecture, design rationale, evaluation and walkthrough |

**Verification.** All 39 offline tests passed. They cover the complete-month window, revenue per distinct order, exact product selection, West Virginia filtering, country-level clarification, provider error references and saving after a schema question. On 29 November 2026 at 18:41 UTC, the live integration with `gemini-3.5-flash-lite` returned **$97.95** for products 101 and 102 over 2024–2026. BigQuery served the application result from cache. An independent uncached job reproduced the revenue, unit and buyer counts. A repeat on 30 November returned **$72.95**, again matching independent SQL. The original application trace was temporary. The job records, exact question, dependency versions, SQL and parameters are available in the [verification guide](docs/verification.md#credentialed-acceptance-run) and [anonymized job evidence](docs/evidence/live-jobs.json). The pilot intent and usability thresholds are proposed targets.
