# Claim Denial Prevention Engine — FirstPass

**Predict and prevent healthcare claim denials *before* submission, with machine learning that runs inside the
database.** FirstPass scores every pending claim in [Exasol](https://www.exasol.com), explains why it is risky,
routes it (auto-submit / human review / block), drafts appeal letters for denials that still happen, and answers
plain-English questions about the revenue cycle.

> *Get paid on the first pass.* Built as an industry use case on the **Exasol Personal** starter kit.
> All data in this repository is **synthetic**. No real patient data (PHI) is included or required.

---

## What it does

| Area | Highlights |
|---|---|
| **Pre-submit scoring** | XGBoost denial-risk model, LightGBM prior-auth model and a scikit-learn coding checker run as **Python UDFs inside Exasol**; models are stored in BucketFS. Every pending claim gets a risk score, top factors (TreeSHAP) and a route. |
| **Work queue** | Fix, review or submit claims; every fix re-scores the claim in-database and is audited. |
| **Claim detail** | Factor-by-factor explanation and live "what if we fix it?" re-scoring. |
| **Denial analytics** | Root causes by CARC/RARC, payer, CPT; before/after go-live comparison. |
| **Appeals** | Ranks denials by expected recovery; drafts appeal letters with Claude (no PHI sent to the LLM). |
| **Ask FirstPass** | Natural-language questions → SQL through the Exasol MCP server, read-only, PHI tables out of reach. |
| **Model health** | Live AUC / F1, calibration, feature drift (PSI) computed in-database; MLflow registry in sync with BucketFS. |
| **Rules & alerts** | Payer × CPT routing thresholds with exact what-if and backtest, configurable guardrails, alert rules → Kafka / Slack, append-only audit. |
| **Import data** | Upload **X12 837P** claims, **X12 835** remittances (ERA) or **CSV** extracts from a billing system or clearinghouse: parsed, validated (per-record errors), previewed, loaded in one transaction, re-scored. Patients matched by member ID, providers by NPI; names/DOB never stored; duplicate files blocked. |
| **Integrations** | Self-service **Add data source** (live PostgreSQL federation; setup SQL for MySQL, SQL Server, Oracle, Snowflake, S3), EHR federation, **FHIR R4** connector (SMART Backend Services auth), **Kafka** real-time scoring. |
| **Activity & logs** | Structured service logs in Exasol, human actions, AI cost tracking. |

Personas: **Billing Manager** (everything), **Coder** (own claims only), **CFO** (aggregates only, no PHI).
The persona switch is a demo control, not authentication.

## Architecture

<p align="center">
  <img src="docs/architecture.svg" width="100%" alt="FirstPass architecture: PostgreSQL EHR and payer portal (live federation), EHR FHIR API (FHIR sync) and Kafka claims stream (stream processor) feed Exasol, which holds the claims data, runs the ML models as Python UDFs, federates sources and stores models in BucketFS; Exasol serves the FirstPass UI, Ask FirstPass (Claude via the read-only MCP server), the integration service, the alert dispatcher and the MLflow registry.">
</p>

## Repository layout

| Path | Contents |
|---|---|
| `data_gen/` | Synthetic data generator (claims, patients, payers, CARC/RARC, ICD-10/CPT) and loader |
| `sql/` | Exasol DDL, feature views, UDFs, queue actions, appeals, logging, monitoring, rules & alerts |
| `slc/` | Custom Python 3.12 script-language container (xgboost, lightgbm, scikit-learn, psycopg) |
| `training/` | Model training notebook / script, feature library, BucketFS deploy |
| `models/v1/` | Trained model artifacts + manifest (deployed to BucketFS) |
| `udfs/` | UDF deployment, database users and grants, tests |
| `dashboards/` | Dash Server app (`claims_shield_app/`), publish and start scripts |
| `streaming/` | Kafka (KRaft) launcher, claim simulator, stream processor, alert dispatcher |
| `federation/` | EHR PostgreSQL, generic federation UDFs, integration service (self-service sources) |
| `ingest/` | X12 837P / 835 parsers, CSV mapping, import service, synthetic sample files (`ingest/samples/`), tests |
| `fhir/` | FHIR R4 client (SMART Backend Services), sync job, local HAPI server, tests |
| `monitoring/` | MLflow server and registry sync |
| `scale/` | 10M-claim scale build and benchmark |

## Running it locally

Requirements: macOS or Linux, Python 3.12, the **Exasol Personal** local deployment (Exasol starter kit),
[Dash Server](https://github.com/exasol) for the UI. An Anthropic API key is optional (appeal letters and free-form
Ask questions; everything else works without it).

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-train.txt
.venv/bin/python data_gen/generate_synthetic_data.py && .venv/bin/python data_gen/load_to_exasol.py
slc/build_deploy_slc.sh && .venv/bin/python slc/activate_slc.py          # in-database Python runtime
training/deploy_models.sh                                                   # models -> BucketFS
.venv/bin/python udfs/deploy_udfs.py                                        # UDFs, users, grants, scoring
dashboards/start_dash_server.sh                                             # UI + EHR, Kafka, FHIR, MLflow, MCP
```

Then open `http://127.0.0.1:5100/apps/claims-shield`.
Credentials are generated into `~/.exasol-starter-kit/credentials/` (mode 600) and never stored in the repository.

Tests: `udfs/test_udfs.py`, `udfs/test_actions.py`, `udfs/test_appeals.py`, `udfs/test_rules.py`,
`ingest/test_ingest.py`, `fhir/test_fhir_client.py`.

## Scale

On a 2-vCPU laptop VM, the dashboards' own SQL stays interactive at **10 million claims** (most queries < 250 ms;
10M claims compress to 0.46 GB in Exasol). In-database scoring: ~16,000 claims/s for the denial-risk model.
See `scale/`.

## Security notes

- Every service uses its own least-privilege Exasol user; PHI tables are never granted to the Ask (LLM) user;
  the CFO view is aggregate-only; rule changes and claim actions are audited (append-only).
- Passwords entered in **Add data source** go only into encrypted Exasol `CONNECTION` objects.
- This is a demo: before any real PHI, add real authentication (OIDC), TLS and auth on Kafka / MCP / MLflow,
  and run only on HIPAA-eligible infrastructure under a BAA.

## Known limitations

- Exasol Personal (nano) cannot run `IMPORT FROM JDBC`, so JDBC virtual schemas (MySQL, SQL Server, Oracle,
  Snowflake) are generated as setup SQL for a full Exasol edition; PostgreSQL federates live via a Python UDF.
- FHIR is tested against a local HAPI FHIR server; connecting a real EHR (e.g. Epic) needs an app registration.
- Synthetic data only.

## License

MIT, see [LICENSE](LICENSE).
