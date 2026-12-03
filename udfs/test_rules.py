#!/usr/bin/env python3
"""
Claims Shield — tests for Screen 8 write path (rules, guardrails, alerts), run AS the dashboard user
CLAIMS_SHIELD_APP with no default schema (like Dash Server), inside one transaction that is rolled back.

    .venv/bin/python udfs/test_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pyexasol

PW = (Path.home() / ".exasol-starter-kit/credentials/claims_shield_app_password").read_text().strip()
S = "STARTER_KIT"
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


def main():
    c = pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_app", password=PW, encryption=True,
                         websocket_sslopt={"cert_reqs": 0}, autocommit=False)

    def run(sql, params=None):
        st = c.execute(sql, params or {})
        cols = [x.upper() for x in st.column_names()]
        return [dict(zip(cols, r)) for r in st.fetchall()]

    def one(sql, params=None):
        return run(sql, params)[0]

    def rule(payer, cpt, a, b, pa, reason="test: tighten thresholds"):
        return one(f"EXECUTE SCRIPT {S}.shield_set_payer_rule({{p}}, {{c}}, {{a}}, {{b}}, {{pa}}, 'test', {{r}})",
                   {"p": payer, "c": cpt, "a": str(a), "b": str(b), "pa": pa, "r": reason})

    try:
        r0 = one(f"SELECT auto_submit_threshold A, block_threshold B, requires_prior_auth P FROM {S}.PAYER_RULES "
                 "WHERE payer_id = 'SUMMIT' AND cpt_code = '99213'")
        a0, b0 = int(r0["A"]), int(r0["B"])
        print("payer rules")
        check("reason required", rule("SUMMIT", "99213", a0, b0 + 1, "N", "")["OUTCOME"] == "REJECTED")
        check("auto > block rejected", rule("SUMMIT", "99213", 70, 60, "N")["OUTCOME"] == "REJECTED")
        check("review band < 5 rejected", rule("SUMMIT", "99213", 60, 62, "N")["OUTCOME"] == "REJECTED")
        check("non-integer rejected", rule("SUMMIT", "99213", "20.5", 65, "N")["OUTCOME"] == "REJECTED")
        check("unknown rule rejected", rule("SUMMIT", "00000", 20, 65, "N")["OUTCOME"] == "REJECTED")
        check("no-op -> NOCHANGE", rule("SUMMIT", "99213", a0, b0, "Y" if r0["P"] else "N")["OUTCOME"] == "NOCHANGE")
        r = rule("SUMMIT", "99213", a0 - 5, b0 - 10, "Y")
        check("valid change OK, 3 fields", r["OUTCOME"] == "OK" and int(r["CHANGES"]) == 3, r)
        n_audit = one(f"SELECT COUNT(*) N FROM {S}.RULE_CHANGES WHERE object_key = 'SUMMIT/99213' AND actor = 'test'")["N"]
        check("audited old -> new", int(n_audit) == 3)

        print("filing limit / settings")
        check("filing limit range", one(f"EXECUTE SCRIPT {S}.shield_set_filing_limit('SUMMIT', '10', 'test', 'too short')")
              ["OUTCOME"] == "REJECTED")
        check("filing limit OK", one(f"EXECUTE SCRIPT {S}.shield_set_filing_limit('SUMMIT', '95', 'test', 'contract amendment')")
              ["OUTCOME"] == "OK")
        check("setting range", one(f"EXECUTE SCRIPT {S}.shield_set_setting('pa_guardrail_prob', '0.05', 'test', 'too low!')")
              ["OUTCOME"] == "REJECTED")
        check("unknown setting", one(f"EXECUTE SCRIPT {S}.shield_set_setting('drop_table', 'x', 'test', 'nope nope')")
              ["OUTCOME"] == "REJECTED")

        # guardrail actually changes routing: coding-FAIL guardrail OFF -> those claims may auto-submit
        def overrides():
            return int(one(f"SELECT COUNT(*) N FROM {S}.CLAIM_SCORES sc JOIN {S}.CLAIMS c ON c.claim_id = sc.claim_id "
                           "WHERE c.status = 'PENDING' AND sc.override_reason LIKE 'Coding edit failed%'")["N"])
        run(f"EXECUTE SCRIPT {S}.shield_score_claims('PENDING')")
        before = overrides()
        check("set coding guardrail OFF",
              one(f"EXECUTE SCRIPT {S}.shield_set_setting('coding_fail_guardrail', 'OFF', 'test', 'what-if test')")
              ["OUTCOME"] == "OK")
        run(f"EXECUTE SCRIPT {S}.shield_score_claims('PENDING')")
        after = overrides()
        check("scoring reads guardrail setting", before > 0 and after == 0, f"before={before} after={after}")
        check("PA guardrail 0.95 accepted",
              one(f"EXECUTE SCRIPT {S}.shield_set_setting('pa_guardrail_prob', '0.95', 'test', 'what-if test')")
              ["OUTCOME"] == "OK")

        print("alert rules / evaluation")
        check("alert threshold range", one(f"EXECUTE SCRIPT {S}.shield_set_alert_rule('high_dollar_block', '5', "
                                           "'CRITICAL', 'IN_APP', 'true', 'test', 'out of range')")["OUTCOME"] == "REJECTED")
        check("unknown channel", one(f"EXECUTE SCRIPT {S}.shield_set_alert_rule('high_dollar_block', '5000', "
                                     "'CRITICAL', 'IN_APP,SMS', 'true', 'test', 'bad channel')")["OUTCOME"] == "REJECTED")
        r = one(f"EXECUTE SCRIPT {S}.shield_set_alert_rule('high_dollar_block', '2000', 'CRITICAL', "
                "'KAFKA, SLACK,KAFKA', 'true', 'test', 'lower the bar')")
        ch = one(f"SELECT channels CH FROM {S}.ALERT_RULES WHERE rule_id = 'high_dollar_block'")["CH"]
        check("channels normalised (IN_APP always on, deduped)", r["OUTCOME"] == "OK" and ch == "IN_APP,KAFKA,SLACK", ch)
        ev1 = {x["RULE_ID"]: int(x["NEW_EVENTS"]) for x in run(f"EXECUTE SCRIPT {S}.shield_evaluate_alerts()")}
        ev2 = {x["RULE_ID"]: int(x["NEW_EVENTS"]) for x in run(f"EXECUTE SCRIPT {S}.shield_evaluate_alerts()")}
        print("     first evaluation:", ev1)
        check("all 4 rule types evaluate", len(ev1) == 4, ev1)
        # the live dispatcher may already have raised these: assert coverage, not "newly fired"
        uncovered = int(one(f"SELECT COUNT(*) N FROM {S}.CLAIMS c JOIN {S}.CLAIM_SCORES sc ON sc.claim_id = c.claim_id "
                            "WHERE c.status = 'PENDING' AND sc.recommended_action = 'BLOCK' AND c.amount >= 2000 "
                            f"AND NOT EXISTS (SELECT 1 FROM {S}.ALERT_EVENTS e WHERE e.dedupe_key = "
                            "'high_dollar_block:' || c.claim_id)")["N"])
        check("every qualifying blocked claim has an alert", uncovered == 0, f"{uncovered} without alert")
        check("dedupe: 2nd evaluation fires nothing new", sum(ev2.values()) == 0, ev2)
        expected = int(one(f"SELECT COUNT(*) N FROM {S}.CLAIMS c JOIN {S}.CLAIM_SCORES sc ON sc.claim_id = c.claim_id "
                           "WHERE c.status = 'PENDING' AND sc.recommended_action = 'BLOCK' AND c.amount >= 2000")["N"])
        got = int(one(f"SELECT COUNT(*) N FROM {S}.ALERT_EVENTS WHERE rule_id = 'high_dollar_block'")["N"])
        check("one event per qualifying claim", got >= expected and ev1["high_dollar_block"] <= expected,
              f"expected {expected}, events {got}")
        ids = ",".join(str(int(x["EVENT_ID"])) for x in run(
            f"SELECT event_id FROM {S}.ALERT_EVENTS WHERE status = 'OPEN' ORDER BY event_id LIMIT 3"))
        r = one(f"EXECUTE SCRIPT {S}.shield_ack_alerts({{ids}}, 'test')", {"ids": ids})
        check("ack 3 alerts", int(r["CHANGES"]) == 3, r)
        check("re-ack is NOCHANGE", one(f"EXECUTE SCRIPT {S}.shield_ack_alerts({{ids}}, 'test')", {"ids": ids})
              ["OUTCOME"] == "NOCHANGE")

        print("least privilege")
        for sql in (f"DELETE FROM {S}.RULE_CHANGES", f"UPDATE {S}.RULE_CHANGES SET actor = 'x'",
                    f"DELETE FROM {S}.PAYER_RULES"):
            try:
                c.execute(sql)
                check(f"denied: {sql}", False)
            except pyexasol.ExaQueryError:
                check(f"denied: {sql}", True)
    finally:
        c.rollback()
        c.close()
    print(f"\n{passed} passed, {failed} failed (all changes rolled back)")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
