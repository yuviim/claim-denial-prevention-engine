#!/usr/bin/env python3
"""
Claims Shield — Brick 5: deploy the scoring UDFs and score the pre-submit queue.

    .venv/bin/python udfs/deploy_udfs.py               # deploy + score PENDING claims
    .venv/bin/python udfs/deploy_udfs.py --scope ALL   # deploy + back-score every claim
    .venv/bin/python udfs/deploy_udfs.py --no-score    # deploy only
"""
from __future__ import annotations

import argparse
import time

import setup_app_user
import setup_ask_user
import setup_stream_user
from shield_db import ROOT, connect, split_sql


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", default="PENDING", help="PENDING | SUBMITTED | PAID | DENIED | ALL")
    ap.add_argument("--no-score", action="store_true")
    args = ap.parse_args()

    conn = connect()
    for sql_file in ("sql/04_udfs.sql", "sql/06_queue_actions.sql", "sql/07_explain_udf.sql", "sql/08_appeals.sql",
                     "sql/11_logging_streaming.sql",
                     "sql/12_model_monitoring.sql", "sql/13_rules_alerts.sql"):
        for s in split_sql((ROOT / sql_file).read_text()):
            conn.execute(s)
            print("  ok:", " ".join(s.split()[:6])[:90])
    # CREATE OR REPLACE drops grants -> re-apply the app user's least-privilege grants
    setup_app_user.apply(conn, quiet=True)
    print("  ok: re-applied CLAIMS_SHIELD_APP grants")
    setup_ask_user.apply(conn, quiet=True)   # PHI-safe views + read-only grants for Ask Shield (MCP)
    print("  ok: re-applied CLAIMS_SHIELD_ASK views + grants")
    setup_stream_user.apply(conn, quiet=True)   # Kafka stream processor user + log grants
    print("  ok: re-applied CLAIMS_SHIELD_STREAM grants")

    if args.no_score:
        return
    t = time.perf_counter()
    res = conn.execute("EXECUTE SCRIPT shield_score_claims({s})", {"s": args.scope})
    rows, cols = res.fetchall(), res.columns()
    print(f"\nEXECUTE SCRIPT shield_score_claims('{args.scope}')  [{time.perf_counter() - t:.1f}s]")
    print("  " + " | ".join(cols))
    for r in rows:
        print("  " + " | ".join(str(v) for v in r))
    conn.close()


if __name__ == "__main__":
    main()
