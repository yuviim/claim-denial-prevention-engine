-- =====================================================================================
-- Claims Shield — Screen 2 write path: queue actions (fix / review / submit) + audit
--
-- Exasol scripts run with the CALLER's privileges, so the dashboard's DB user
-- (claims_shield_app, see udfs/setup_app_user.py) holds only:
--   SELECT on the schema, EXECUTE on the Claims Shield UDFs/scripts,
--   UPDATE on claims, INSERT/UPDATE on claim_scores, INSERT on claim_actions.
-- Business rules live HERE, not in the UI, so every client gets the same guardrails:
--   * only PENDING claims can change
--   * BLOCK claims can never be submitted; fix + re-score first
--   * REVIEW claims need a reviewer note to be approved
--   * fixes are validated (billable ICD-10, RT/LT, auth-number format, active coverage)
--   * every fix re-scores the claim in-database and is logged with risk before/after
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

-- Audit trail (kept across redeploys)
CREATE TABLE IF NOT EXISTS claim_actions (
    action_id      DECIMAL(18,0) IDENTITY NOT NULL,
    claim_id       VARCHAR(12)   NOT NULL,
    action_type    VARCHAR(20)   NOT NULL,   -- SUBMIT | APPROVE_SUBMIT | BULK_SUBMIT | HOLD | FIX_*
    field_changed  VARCHAR(30),
    old_value      VARCHAR(100),
    new_value      VARCHAR(100),
    risk_before    DECIMAL(5,2),
    risk_after     DECIMAL(5,2),
    route_before   VARCHAR(12),
    route_after    VARCHAR(12),
    actor          VARCHAR(60)   NOT NULL,
    note           VARCHAR(1000),
    created_at     TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT pk_claim_actions PRIMARY KEY (action_id) ENABLE,
    CONSTRAINT fk_actions_claim FOREIGN KEY (claim_id) REFERENCES claims (claim_id) DISABLE
);

-- EXECUTE SCRIPT shield_claim_action('CLM00011659', 'FIX_MODIFIER', 'RT', 'billing_manager', NULL);
-- actions: SUBMIT | APPROVE_SUBMIT (note required) | HOLD (note required)
--          FIX_ICD (arg = new ICD-10) | FIX_MODIFIER (arg = RT|LT) | FIX_PA (arg = auth number)
--          FIX_PAYER (re-bill to the payer active on the date of service)
CREATE OR REPLACE SCRIPT shield_claim_action(p_claim_id, p_action, p_arg, p_actor, p_note) RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    import('STARTER_KIT.SHIELD_LIB', 'lib')
    local COLS = "claim_id VARCHAR(12), outcome VARCHAR(10), msg VARCHAR(500), risk_before DOUBLE, risk_after DOUBLE, route_before VARCHAR(12), route_after VARCHAR(12)"

    local function str(v)             -- Exasol NULL / Lua nil / blank -> nil, else trimmed string
        if v == nil or v == null then return nil end
        local t = (string.gsub(tostring(v), '^%s*(.-)%s*$', '%1'))
        if t == '' then return nil end
        return t
    end
    local function nn(v) if v == nil then return null end return v end
    local function show(v) if v == nil or v == null then return 'none' end return tostring(v) end

    local action, arg, actor, note = str(p_action), str(p_arg), str(p_actor) or 'unknown', str(p_note)

    local function finish(outcome, msg, rb, ra, tb, ta)
        exit({{p_claim_id, outcome, msg, nn(rb), nn(ra), nn(tb), nn(ta)}}, COLS)
    end

    local r = query([[
        SELECT c.status, c.payer_id, c.icd10_code, c.modifier, c.prior_auth_number,
               CAST(s.risk_score AS DOUBLE) AS risk, s.recommended_action AS route
        FROM claims c LEFT JOIN claim_scores s ON s.claim_id = c.claim_id
        WHERE c.claim_id = :id]], {id = nn(str(p_claim_id))})
    if #r == 0 then finish('REJECTED', 'Claim not found') end
    local c = r[1]
    local rb, tb = c.RISK, c.ROUTE
    local function reject(msg) finish('REJECTED', msg, rb, rb, tb, tb) end
    if c.STATUS ~= 'PENDING' then reject('Claim is ' .. c.STATUS .. '; only PENDING claims can be changed') end

    local function log(field, old, new, ra, ta)
        query([[INSERT INTO claim_actions (claim_id, action_type, field_changed, old_value, new_value,
                    risk_before, risk_after, route_before, route_after, actor, note)
                VALUES (:id, :a, :f, :o, :n, :rb, :ra, :tb, :ta, :actor, :note)]],
              {id = p_claim_id, a = action, f = nn(field), o = nn(old), n = nn(new), rb = nn(rb), ra = nn(ra),
               tb = nn(tb), ta = nn(ta), actor = actor, note = nn(note)})
    end

    local function submit()
        query([[UPDATE claims SET status = 'SUBMITTED', submit_date = CURRENT_DATE
                WHERE claim_id = :id AND status = 'PENDING']], {id = p_claim_id})
        log('status', 'PENDING', 'SUBMITTED', rb, tb)
        finish('OK', 'Submitted to ' .. c.PAYER_ID .. ' as an 837P claim', rb, rb, tb, tb)
    end

    if action == 'SUBMIT' then
        if tb ~= 'AUTO_SUBMIT' then
            reject('Only AUTO_SUBMIT claims can be submitted directly; this claim is ' .. show(tb) ..
                   '. Fix it, or approve it with a reviewer note.')
        end
        submit()
    elseif action == 'APPROVE_SUBMIT' then
        if tb == 'BLOCK' then reject('BLOCK claims cannot be submitted. Apply a fix (it re-scores the claim) first.') end
        if note == nil or #note < 5 then reject('Approving a claim requires a reviewer note (at least 5 characters).') end
        submit()
    elseif action == 'HOLD' then
        if note == nil or #note < 5 then reject('A hold requires a note (at least 5 characters).') end
        log('hold', nil, nil, rb, tb)
        finish('OK', 'Claim held: ' .. note, rb, rb, tb, tb)
    end

    local field, old, new
    if action == 'FIX_ICD' then
        if arg == nil then reject('Choose the replacement ICD-10-CM code.') end
        arg = string.upper(arg)
        local ok = query([[SELECT code FROM code_reference
                           WHERE code = :c AND code_system = 'ICD-10-CM' AND is_billable AND termination_date IS NULL]],
                         {c = arg})
        if #ok == 0 then reject(arg .. ' is not a valid, billable ICD-10-CM code.') end
        field, old, new = 'icd10_code', c.ICD10_CODE, arg
    elseif action == 'FIX_MODIFIER' then
        if arg ~= 'RT' and arg ~= 'LT' then reject('Laterality modifier must be RT or LT.') end
        field, old, new = 'modifier', c.MODIFIER, arg
    elseif action == 'FIX_PA' then
        if arg == nil or #arg > 15 or not string.match(arg, '^[%w%-]+$') then
            reject('Authorization number must be 1-15 letters, digits or dashes.')
        end
        field, old, new = 'prior_auth_number', c.PRIOR_AUTH_NUMBER, string.upper(arg)
    elseif action == 'FIX_PAYER' then
        local e = query([[
            SELECT e.payer_id FROM eligibility e JOIN claims cl ON cl.patient_id = e.patient_id
            WHERE cl.claim_id = :id
              AND cl.service_date BETWEEN e.effective_date AND COALESCE(e.term_date, DATE '9999-12-31')]],
            {id = p_claim_id})
        if #e == 0 then reject('No coverage was active on the date of service: route to self-pay / patient billing.') end
        if e[1].PAYER_ID == c.PAYER_ID then reject('Billed payer already matches the coverage active on the date of service.') end
        field, old, new = 'payer_id', c.PAYER_ID, e[1].PAYER_ID
    else
        reject('Unknown action ' .. show(action))
    end

    -- field comes from the fixed set above, never from user input
    query([[UPDATE claims SET ]] .. field .. [[ = :v WHERE claim_id = :id]], {v = new, id = p_claim_id})
    lib.score('claim_id = :v', {v = p_claim_id})
    local n = query([[SELECT CAST(risk_score AS DOUBLE) AS risk, recommended_action AS route
                      FROM claim_scores WHERE claim_id = :id]], {id = p_claim_id})
    local ra, ta = n[1].RISK, n[1].ROUTE
    log(field, old, new, ra, ta)
    finish('OK', field .. ': ' .. show(old) .. ' -> ' .. new .. ', re-scored in Exasol', rb, ra, tb, ta)
/

-- Submit every AUTO_SUBMIT claim in scope (payer / coder optional) in one statement.
-- EXECUTE SCRIPT shield_bulk_submit('billing_manager', NULL, NULL);
CREATE OR REPLACE SCRIPT shield_bulk_submit(p_actor, p_payer, p_coder) RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    local actor = p_actor
    if actor == null then actor = 'unknown' end
    local params = {actor = actor, payer = p_payer, coder = p_coder}
    local scope = [[
        FROM claims c JOIN claim_scores s ON s.claim_id = c.claim_id
        WHERE c.status = 'PENDING' AND s.recommended_action = 'AUTO_SUBMIT'
          AND (:payer IS NULL OR c.payer_id = :payer)
          AND (:coder IS NULL OR c.coder_id = :coder)]]
    local t = query([[SELECT COUNT(*) AS n, CAST(COALESCE(SUM(c.amount), 0) AS DOUBLE) AS amt ]] .. scope, params)
    query([[INSERT INTO claim_actions (claim_id, action_type, field_changed, old_value, new_value,
                risk_before, risk_after, route_before, route_after, actor)
            SELECT c.claim_id, 'BULK_SUBMIT', 'status', 'PENDING', 'SUBMITTED', s.risk_score, s.risk_score,
                   s.recommended_action, s.recommended_action, :actor ]] .. scope, params)
    query([[UPDATE claims SET status = 'SUBMITTED', submit_date = CURRENT_DATE
            WHERE claim_id IN (SELECT c.claim_id ]] .. scope .. [[)]], params)
    exit({{t[1].N, t[1].AMT}}, "submitted_claims DECIMAL(18,0), billed_amount DOUBLE")
/

-- ADMIN ONLY (not granted to the app user): undo every queue action so a demo can be re-run.
-- Restores fixed fields (newest first), returns submitted claims to PENDING, clears the audit
-- log and re-scores the queue.   EXECUTE SCRIPT shield_demo_reset();
CREATE OR REPLACE SCRIPT shield_demo_reset() RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    import('STARTER_KIT.SHIELD_LIB', 'lib')
    local allowed = {icd10_code = true, modifier = true, prior_auth_number = true, payer_id = true}
    local fixes = query([[SELECT claim_id, field_changed, old_value FROM claim_actions
                          WHERE action_type LIKE 'FIX%' ORDER BY action_id DESC]])
    for i = 1, #fixes do
        local f = fixes[i].FIELD_CHANGED
        if allowed[f] then
            query([[UPDATE claims SET ]] .. f .. [[ = :v WHERE claim_id = :id]],
                  {v = fixes[i].OLD_VALUE, id = fixes[i].CLAIM_ID})
        end
    end
    local sub = query([[UPDATE claims SET status = 'PENDING', submit_date = NULL
                        WHERE claim_id IN (SELECT claim_id FROM claim_actions WHERE field_changed = 'status')]])
    -- appeals: restore status (newest first) and clear drafted letters
    local ap = query([[SELECT claim_id, old_value FROM claim_actions
                       WHERE field_changed = 'appeal_status' ORDER BY action_id DESC]])
    for i = 1, #ap do
        query([[UPDATE denial_history SET appeal_status = :v, appeal_submitted_date = NULL WHERE claim_id = :id]],
              {v = ap[i].OLD_VALUE, id = ap[i].CLAIM_ID})
    end
    query([[DELETE FROM appeal_letters]])
    -- streamed claims (Kafka) are demo traffic: remove them with their scores and lineage
    local streamed = query([[SELECT COUNT(*) AS n FROM stream_ingest]])[1].N
    query([[DELETE FROM claim_scores WHERE claim_id IN (SELECT claim_id FROM stream_ingest)]])
    query([[DELETE FROM claims WHERE claim_id IN (SELECT claim_id FROM stream_ingest)]])
    query([[DELETE FROM stream_ingest]])
    local n = query([[SELECT COUNT(*) AS n FROM claim_actions]])
    query([[DELETE FROM claim_actions]])
    lib.score('status = :v', {v = 'PENDING'})
    exit({{#fixes, sub.rows_affected, n[1].N}}, "fixes_reverted DECIMAL(18,0), claims_unsubmitted DECIMAL(18,0), actions_cleared DECIMAL(18,0)")
/
