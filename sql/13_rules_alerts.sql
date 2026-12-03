-- =====================================================================================
-- Claims Shield — Screen 8 Rules & Alerts: configurable routing, guardrails, alerting, audit
--
-- Business rules are enforced HERE (not in the UI): every change is validated, needs a reason,
-- and is written to RULE_CHANGES with old -> new value. Scripts run with the CALLER's rights;
-- grants are in udfs/setup_app_user.py and udfs/setup_stream_user.py.
--
--   SHIELD_SETTINGS   global guardrails read by SHIELD_LIB at every scoring run
--   RULE_CHANGES      audit trail of every rule / threshold / setting / alert-rule change
--   ALERT_RULES       parameterized alert rules (fixed rule TYPES; no free-form SQL)
--   ALERT_EVENTS      fired alerts, deduplicated on dedupe_key; delivery state per channel
--
--   shield_set_payer_rule(payer, cpt, auto, block, requires_pa, actor, reason)
--   shield_set_filing_limit(payer, days, actor, reason)
--   shield_set_setting(key, value, actor, reason)
--   shield_set_alert_rule(rule_id, threshold, severity, channels, enabled, actor, reason)
--   shield_evaluate_alerts()                 -> rules evaluated in-database, new events
--   shield_ack_alerts(event_ids_csv, actor)
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE TABLE IF NOT EXISTS shield_settings (
    setting_key    VARCHAR(60)   NOT NULL,
    setting_value  VARCHAR(200)  NOT NULL,
    description    VARCHAR(500),
    updated_at     TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_by     VARCHAR(60)   DEFAULT 'system' NOT NULL,
    CONSTRAINT pk_shield_settings PRIMARY KEY (setting_key) ENABLE
);

MERGE INTO shield_settings t USING (
    SELECT 'pa_guardrail_prob' AS k, '0.5' AS v,
           'A claim the PA model thinks likely needs prior auth (P >= this) with no auth on file can never auto-submit' AS d
    FROM DUAL UNION ALL
    SELECT 'coding_fail_guardrail', 'ON',
           'ON: a hard coding-edit FAIL (NCCI / ICD-10 validity / laterality) can never auto-submit' FROM DUAL
) s ON t.setting_key = s.k
WHEN NOT MATCHED THEN INSERT (setting_key, setting_value, description) VALUES (s.k, s.v, s.d);

CREATE TABLE IF NOT EXISTS rule_changes (
    change_id    DECIMAL(18,0) IDENTITY NOT NULL,
    changed_at   TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    actor        VARCHAR(60)   NOT NULL,
    object_type  VARCHAR(20)   NOT NULL,     -- PAYER_RULE | FILING_LIMIT | SETTING | ALERT_RULE
    object_key   VARCHAR(60)   NOT NULL,     -- e.g. SUMMIT/27447, NORTHBRIDGE, pa_guardrail_prob, high_dollar_block
    field_name   VARCHAR(40)   NOT NULL,
    old_value    VARCHAR(200),
    new_value    VARCHAR(200),
    reason       VARCHAR(1000) NOT NULL,
    CONSTRAINT pk_rule_changes PRIMARY KEY (change_id) ENABLE
);

CREATE TABLE IF NOT EXISTS alert_rules (
    rule_id            VARCHAR(40)   NOT NULL,
    rule_type          VARCHAR(30)   NOT NULL,   -- HIGH_DOLLAR_BLOCK | FILING_DEADLINE | BLOCK_RATE | PAYER_DENIAL_SPIKE
    name               VARCHAR(100)  NOT NULL,
    threshold          DOUBLE        NOT NULL,
    unit               VARCHAR(20)   NOT NULL,
    severity           VARCHAR(10)   NOT NULL,   -- CRITICAL | WARNING | INFO
    channels           VARCHAR(60)   NOT NULL,   -- comma list of IN_APP, KAFKA, SLACK
    enabled            BOOLEAN       NOT NULL,
    description        VARCHAR(500),
    last_evaluated_at  TIMESTAMP,
    updated_at         TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_by         VARCHAR(60)   DEFAULT 'system' NOT NULL,
    CONSTRAINT pk_alert_rules PRIMARY KEY (rule_id) ENABLE
);

MERGE INTO alert_rules t USING (
    SELECT 'high_dollar_block' AS id, 'HIGH_DOLLAR_BLOCK' AS ty, 'High-dollar claim blocked' AS nm, 5000 AS th,
           'USD' AS un, 'CRITICAL' AS sv, 'IN_APP,KAFKA,SLACK' AS ch,
           'A pending claim at or above this billed amount is routed BLOCK' AS ds FROM DUAL UNION ALL
    SELECT 'filing_deadline', 'FILING_DEADLINE', 'Timely-filing deadline approaching', 7, 'days', 'WARNING',
           'IN_APP,KAFKA', 'A pending claim has this many days or fewer left before the payer filing limit (CARC CO-29)'
           FROM DUAL UNION ALL
    SELECT 'block_rate', 'BLOCK_RATE', 'Block-rate spike', 15, '%', 'WARNING', 'IN_APP,KAFKA,SLACK',
           'Share of pending claims scored in the last 60 min routed BLOCK (min 20 claims)' FROM DUAL UNION ALL
    SELECT 'payer_denial_spike', 'PAYER_DENIAL_SPIKE', 'Payer denial-rate spike', 3, 'pp', 'WARNING',
           'IN_APP,SLACK', 'Payer denial rate over the last 30 days vs the 90 days before, in percentage points (min 50 claims)'
           FROM DUAL
) s ON t.rule_id = s.id
WHEN NOT MATCHED THEN INSERT (rule_id, rule_type, name, threshold, unit, severity, channels, enabled, description)
    VALUES (s.id, s.ty, s.nm, s.th, s.un, s.sv, s.ch, TRUE, s.ds);

CREATE TABLE IF NOT EXISTS alert_events (
    event_id       DECIMAL(18,0) IDENTITY NOT NULL,
    rule_id        VARCHAR(40)   NOT NULL,
    dedupe_key     VARCHAR(120)  NOT NULL,
    fired_at       TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    severity       VARCHAR(10)   NOT NULL,
    title          VARCHAR(300)  NOT NULL,
    claim_id       VARCHAR(12),
    payer_id       VARCHAR(20),
    amount         DECIMAL(12,2),
    metric_value   DOUBLE,
    channels       VARCHAR(60)   NOT NULL,
    status         VARCHAR(10)   DEFAULT 'OPEN' NOT NULL,   -- OPEN | ACKED
    acked_by       VARCHAR(60),
    acked_at       TIMESTAMP,
    kafka_sent_at  TIMESTAMP,
    slack_sent_at  TIMESTAMP,
    slack_error    VARCHAR(300),
    CONSTRAINT pk_alert_events PRIMARY KEY (event_id) ENABLE
);

-- ------------------------------------------------------------------------------------------
CREATE OR REPLACE SCRIPT shield_set_payer_rule(p_payer, p_cpt, p_auto, p_block, p_requires_pa, p_actor, p_reason)
RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "outcome VARCHAR(10), msg VARCHAR(500), changes DECIMAL(3,0)"
    local function str(v)
        if v == nil or v == null then return nil end
        local t = (string.gsub(tostring(v), '^%s*(.-)%s*$', '%1'))
        if t == '' then return nil end
        return t
    end
    local function done(o, m, n) exit({{o, m, n or 0}}, COLS) end
    local payer, cpt, actor, reason = str(p_payer), str(p_cpt), str(p_actor) or 'unknown', str(p_reason)
    local auto, block = tonumber(str(p_auto)), tonumber(str(p_block))
    local pa = str(p_requires_pa)
    if reason == nil or #reason < 5 then done('REJECTED', 'A reason (min 5 characters) is required for every rule change') end
    if auto == nil or block == nil or auto ~= math.floor(auto) or block ~= math.floor(block) then
        done('REJECTED', 'Thresholds must be whole risk scores (0-100)') end
    if auto < 1 or block > 100 or auto > block then
        done('REJECTED', 'Need 1 <= auto-submit threshold <= block threshold <= 100 (got ' .. auto .. ' / ' .. block .. ')') end
    if block - auto < 5 then done('REJECTED', 'Keep a REVIEW band of at least 5 points between the thresholds') end
    local new_pa
    if pa == 'Y' or pa == 'true' or pa == 'TRUE' or pa == '1' then new_pa = true
    elseif pa == 'N' or pa == 'false' or pa == 'FALSE' or pa == '0' then new_pa = false
    else done('REJECTED', 'requires_prior_auth must be Y or N') end

    local r = query([[SELECT auto_submit_threshold a, block_threshold b, requires_prior_auth p FROM payer_rules
                      WHERE payer_id = :py AND cpt_code = :c]], {py = payer or null, c = cpt or null})
    if #r == 0 then done('REJECTED', 'No rule for ' .. tostring(payer) .. ' / ' .. tostring(cpt)) end
    local old_a, old_b, old_p = tonumber(tostring(r[1].A)), tonumber(tostring(r[1].B)), r[1].P
    local key = payer .. '/' .. cpt
    local n = 0
    local function audit(field, old, new)
        query([[INSERT INTO rule_changes (actor, object_type, object_key, field_name, old_value, new_value, reason)
                VALUES (:a, 'PAYER_RULE', :k, :f, :o, :n, :r)]],
              {a = actor, k = key, f = field, o = tostring(old), n = tostring(new), r = reason})
        n = n + 1
    end
    if old_a ~= auto then audit('auto_submit_threshold', old_a, auto) end
    if old_b ~= block then audit('block_threshold', old_b, block) end
    if old_p ~= new_pa then audit('requires_prior_auth', old_p, new_pa) end
    if n == 0 then done('NOCHANGE', key .. ': no change', 0) end
    query([[UPDATE payer_rules SET auto_submit_threshold = :a, block_threshold = :b, requires_prior_auth = :p
            WHERE payer_id = :py AND cpt_code = :c]], {a = auto, b = block, p = new_pa, py = payer, c = cpt})
    done('OK', key .. ': ' .. n .. ' field(s) changed', n)
/

CREATE OR REPLACE SCRIPT shield_set_filing_limit(p_payer, p_days, p_actor, p_reason) RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "outcome VARCHAR(10), msg VARCHAR(500), changes DECIMAL(3,0)"
    local function done(o, m, n) exit({{o, m, n or 0}}, COLS) end
    local reason = (p_reason ~= null and p_reason ~= nil) and tostring(p_reason) or ''
    if #reason < 5 then done('REJECTED', 'A reason (min 5 characters) is required') end
    local days = tonumber(tostring(p_days))
    if days == nil or days ~= math.floor(days) or days < 30 or days > 730 then
        done('REJECTED', 'Filing limit must be a whole number of days between 30 and 730') end
    local r = query([[SELECT filing_limit_days d FROM payers WHERE payer_id = :p]], {p = p_payer})
    if #r == 0 then done('REJECTED', 'Unknown payer ' .. tostring(p_payer)) end
    local old = tonumber(tostring(r[1].D))
    if old == days then done('NOCHANGE', tostring(p_payer) .. ': no change') end
    query([[UPDATE payers SET filing_limit_days = :d WHERE payer_id = :p]], {d = days, p = p_payer})
    query([[INSERT INTO rule_changes (actor, object_type, object_key, field_name, old_value, new_value, reason)
            VALUES (:a, 'FILING_LIMIT', :k, 'filing_limit_days', :o, :n, :r)]],
          {a = p_actor, k = p_payer, o = tostring(old), n = tostring(days), r = reason})
    done('OK', p_payer .. ': filing limit ' .. old .. ' -> ' .. days .. ' days', 1)
/

CREATE OR REPLACE SCRIPT shield_set_setting(p_key, p_value, p_actor, p_reason) RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "outcome VARCHAR(10), msg VARCHAR(500), changes DECIMAL(3,0)"
    local function done(o, m, n) exit({{o, m, n or 0}}, COLS) end
    local reason = (p_reason ~= null and p_reason ~= nil) and tostring(p_reason) or ''
    if #reason < 5 then done('REJECTED', 'A reason (min 5 characters) is required') end
    local v = (p_value ~= null and p_value ~= nil) and tostring(p_value) or ''
    if p_key == 'pa_guardrail_prob' then
        local x = tonumber(v)
        if x == nil or x < 0.2 or x > 0.95 then done('REJECTED', 'PA guardrail probability must be between 0.20 and 0.95') end
        v = string.format('%.2f', x)
    elseif p_key == 'coding_fail_guardrail' then
        if v ~= 'ON' and v ~= 'OFF' then done('REJECTED', 'coding_fail_guardrail must be ON or OFF') end
    else
        done('REJECTED', 'Unknown setting ' .. tostring(p_key))
    end
    local r = query([[SELECT setting_value s FROM shield_settings WHERE setting_key = :k]], {k = p_key})
    local old = (#r > 0) and r[1].S or null
    if old == v then done('NOCHANGE', p_key .. ': no change') end
    query([[UPDATE shield_settings SET setting_value = :v, updated_at = CURRENT_TIMESTAMP, updated_by = :a
            WHERE setting_key = :k]], {v = v, a = p_actor, k = p_key})
    query([[INSERT INTO rule_changes (actor, object_type, object_key, field_name, old_value, new_value, reason)
            VALUES (:a, 'SETTING', :k, 'setting_value', :o, :n, :r)]],
          {a = p_actor, k = p_key, o = old, n = v, r = reason})
    done('OK', p_key .. ': ' .. tostring(old) .. ' -> ' .. v, 1)
/

CREATE OR REPLACE SCRIPT shield_set_alert_rule(p_rule_id, p_threshold, p_severity, p_channels, p_enabled, p_actor, p_reason)
RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "outcome VARCHAR(10), msg VARCHAR(500), changes DECIMAL(3,0)"
    local function done(o, m, n) exit({{o, m, n or 0}}, COLS) end
    local reason = (p_reason ~= null and p_reason ~= nil) and tostring(p_reason) or ''
    if #reason < 5 then done('REJECTED', 'A reason (min 5 characters) is required') end
    local r = query([[SELECT rule_type t, threshold th, severity sv, channels ch, enabled en FROM alert_rules
                      WHERE rule_id = :id]], {id = p_rule_id})
    if #r == 0 then done('REJECTED', 'Unknown alert rule ' .. tostring(p_rule_id)) end
    local old = r[1]
    local th = tonumber(tostring(p_threshold))
    local limits = {HIGH_DOLLAR_BLOCK = {100, 1000000}, FILING_DEADLINE = {1, 60}, BLOCK_RATE = {1, 100},
                    PAYER_DENIAL_SPIKE = {0.5, 50}}
    local lim = limits[old.T]
    if th == nil or th < lim[1] or th > lim[2] then
        done('REJECTED', 'Threshold for ' .. old.T .. ' must be between ' .. lim[1] .. ' and ' .. lim[2]) end
    local sev = tostring(p_severity)
    if sev ~= 'CRITICAL' and sev ~= 'WARNING' and sev ~= 'INFO' then done('REJECTED', 'Severity must be CRITICAL, WARNING or INFO') end
    -- channels: normalised, de-duplicated, from the allowed set; IN_APP is always on
    local seen, list = {IN_APP = true}, {'IN_APP'}
    for c in string.gmatch(tostring(p_channels), '[^,%s]+') do
        if c ~= 'IN_APP' and c ~= 'KAFKA' and c ~= 'SLACK' then done('REJECTED', 'Unknown channel ' .. c) end
        if not seen[c] then seen[c] = true; list[#list + 1] = c end
    end
    local ch = table.concat(list, ',')
    local en = (tostring(p_enabled) == 'true' or tostring(p_enabled) == 'Y' or tostring(p_enabled) == '1')
    local n = 0
    local function audit(field, o, nv)
        query([[INSERT INTO rule_changes (actor, object_type, object_key, field_name, old_value, new_value, reason)
                VALUES (:a, 'ALERT_RULE', :k, :f, :o, :n, :r)]],
              {a = p_actor, k = p_rule_id, f = field, o = tostring(o), n = tostring(nv), r = reason})
        n = n + 1
    end
    if tonumber(tostring(old.TH)) ~= th then audit('threshold', tonumber(tostring(old.TH)), th) end
    if old.SV ~= sev then audit('severity', old.SV, sev) end
    if old.CH ~= ch then audit('channels', old.CH, ch) end
    if old.EN ~= en then audit('enabled', old.EN, en) end
    if n == 0 then done('NOCHANGE', p_rule_id .. ': no change') end
    query([[UPDATE alert_rules SET threshold = :th, severity = :sv, channels = :ch, enabled = :en,
                   updated_at = CURRENT_TIMESTAMP, updated_by = :a WHERE rule_id = :id]],
          {th = th, sv = sev, ch = ch, en = en, a = p_actor, id = p_rule_id})
    done('OK', p_rule_id .. ': ' .. n .. ' field(s) changed', n)
/

-- Every rule TYPE is a fixed, reviewed SELECT producing the same columns; only the threshold is a
-- bound parameter. New events are inserted once per dedupe_key (per claim, per hour, per payer-day).
CREATE OR REPLACE SCRIPT shield_evaluate_alerts() RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local SOURCES = {
        HIGH_DOLLAR_BLOCK = [[
            SELECT :rid || ':' || c.claim_id AS dedupe_key, c.claim_id, c.payer_id, c.amount,
                   CAST(sc.risk_score AS DOUBLE) AS metric_value,
                   'Blocked $' || CAST(ROUND(c.amount, 0) AS VARCHAR(20)) || ' claim ' || c.claim_id || ' (' ||
                   c.payer_id || ', CPT ' || c.cpt_code || ', risk ' || CAST(ROUND(sc.risk_score, 0) AS VARCHAR(5)) || ')' AS title
            FROM claims c JOIN claim_scores sc ON sc.claim_id = c.claim_id
            WHERE c.status = 'PENDING' AND sc.recommended_action = 'BLOCK' AND c.amount >= :thr]],
        FILING_DEADLINE = [[
            SELECT :rid || ':' || f.claim_id, f.claim_id, f.payer_id, f.amount, CAST(f.days_left_to_filing_limit AS DOUBLE),
                   'Claim ' || f.claim_id || ': ' || CAST(f.days_left_to_filing_limit AS VARCHAR(6)) ||
                   ' day(s) left to file with ' || f.payer_id || ' (CO-29 risk)'
            FROM claim_features_v f
            WHERE f.status = 'PENDING' AND f.days_left_to_filing_limit >= 0 AND f.days_left_to_filing_limit <= :thr]],
        BLOCK_RATE = [[
            SELECT :rid || ':' || TO_CHAR(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24'), CAST(NULL AS VARCHAR(12)),
                   CAST(NULL AS VARCHAR(20)), CAST(NULL AS DECIMAL(12,2)), rate,
                   'Block rate ' || CAST(ROUND(rate, 1) AS VARCHAR(10)) || '% on ' || CAST(n AS VARCHAR(10)) ||
                   ' claims scored in the last hour'
            FROM (SELECT COUNT(*) AS n,
                         100.0 * SUM(CASE WHEN sc.recommended_action = 'BLOCK' THEN 1 ELSE 0 END) / COUNT(*) AS rate
                  FROM claim_scores sc JOIN claims c ON c.claim_id = sc.claim_id
                  WHERE c.status = 'PENDING' AND sc.scored_at >= ADD_MINUTES(CURRENT_TIMESTAMP, -60)) x
            WHERE n >= 20 AND rate >= :thr]],
        PAYER_DENIAL_SPIKE = [[
            SELECT :rid || ':' || payer_id || ':' || TO_CHAR(as_of, 'YYYY-MM-DD'), CAST(NULL AS VARCHAR(12)), payer_id,
                   CAST(NULL AS DECIMAL(12,2)), (cur_rate - prev_rate) * 100,
                   payer_id || ' denial rate ' || CAST(ROUND(cur_rate * 100, 1) AS VARCHAR(10)) || '% (last 30d) vs ' ||
                   CAST(ROUND(prev_rate * 100, 1) AS VARCHAR(10)) || '% (prior 90d)'
            FROM (SELECT c.payer_id, a.as_of,
                         AVG(CASE WHEN c.adjudication_date > ADD_DAYS(a.as_of, -30)
                                  THEN CASE WHEN c.status = 'DENIED' THEN 1.0 ELSE 0.0 END END) AS cur_rate,
                         AVG(CASE WHEN c.adjudication_date <= ADD_DAYS(a.as_of, -30)
                                  THEN CASE WHEN c.status = 'DENIED' THEN 1.0 ELSE 0.0 END END) AS prev_rate,
                         SUM(CASE WHEN c.adjudication_date > ADD_DAYS(a.as_of, -30) THEN 1 ELSE 0 END) AS n_recent
                  FROM claims c CROSS JOIN (SELECT MAX(adjudication_date) AS as_of FROM claims) a
                  WHERE c.status IN ('PAID', 'DENIED') AND c.adjudication_date > ADD_DAYS(a.as_of, -120)
                  GROUP BY c.payer_id, a.as_of) x
            WHERE n_recent >= 50 AND (cur_rate - prev_rate) * 100 >= :thr]],
    }
    local rules = query([[SELECT rule_id, rule_type, threshold, severity, channels FROM alert_rules
                          WHERE enabled ORDER BY rule_id]])
    local out = {}
    for i = 1, #rules do
        local r = rules[i]
        local src = SOURCES[r.RULE_TYPE]
        local fired = 0
        if src then
            local res = query([[
                MERGE INTO alert_events t USING (
                    SELECT * FROM (]] .. src .. [[) AS q(dedupe_key, claim_id, payer_id, amount, metric_value, title)
                ) s ON t.dedupe_key = s.dedupe_key
                WHEN NOT MATCHED THEN INSERT (rule_id, dedupe_key, severity, title, claim_id, payer_id, amount,
                                              metric_value, channels)
                VALUES (:rid, s.dedupe_key, :sev, s.title, s.claim_id, s.payer_id, s.amount, s.metric_value, :ch)]],
                {rid = r.RULE_ID, thr = r.THRESHOLD, sev = r.SEVERITY, ch = r.CHANNELS})
            fired = res.rows_affected or 0
        end
        query([[UPDATE alert_rules SET last_evaluated_at = CURRENT_TIMESTAMP WHERE rule_id = :id]], {id = r.RULE_ID})
        out[#out + 1] = {r.RULE_ID, fired}
    end
    if #out == 0 then out[1] = {'(no enabled rules)', 0} end
    exit(out, "rule_id VARCHAR(40), new_events DECIMAL(18,0)")
/

CREATE OR REPLACE SCRIPT shield_ack_alerts(p_event_ids, p_actor) RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local n = 0
    for id in string.gmatch(tostring(p_event_ids), '%d+') do
        local r = query([[UPDATE alert_events SET status = 'ACKED', acked_by = :a, acked_at = CURRENT_TIMESTAMP
                          WHERE event_id = :id AND status = 'OPEN']], {a = p_actor, id = tonumber(id)})
        n = n + (r.rows_affected or 0)
    end
    exit({{n == 0 and 'NOCHANGE' or 'OK', n .. ' alert(s) acknowledged', n}},
         "outcome VARCHAR(10), msg VARCHAR(500), changes DECIMAL(3,0)")
/
