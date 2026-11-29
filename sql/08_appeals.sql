-- =====================================================================================
-- Claims Shield — Screen 5: Appeals Management write path
--
-- appeal_letters       : every draft, versioned. Letters are stored WITH PHI placeholders
--                        ([PATIENT NAME], [MEMBER ID], [DATE OF BIRTH]); the app fills them in
--                        locally at display / download time, so neither the LLM prompt nor the
--                        stored drafts contain patient identifiers.
-- shield_save_letter   : validates the denial is still appealable, stores the next version
-- shield_appeal_action : SUBMIT_APPEAL (needs a saved letter, deadline not passed)
--                        WRITE_OFF     (needs a note)
-- Both log to claim_actions (field appeal_status) so shield_demo_reset can undo them.
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE TABLE IF NOT EXISTS appeal_letters (
    letter_id      DECIMAL(18,0) IDENTITY NOT NULL,
    claim_id       VARCHAR(12)    NOT NULL,
    version        DECIMAL(4,0)   NOT NULL,
    letter_source  VARCHAR(20)    NOT NULL,   -- CLAUDE | TEMPLATE
    model          VARCHAR(60),               -- model that served the request (after any fallback)
    letter_text    VARCHAR(20000) NOT NULL,   -- contains PHI placeholders, never PHI
    enclosures     VARCHAR(2000),
    input_tokens   DECIMAL(9,0),
    output_tokens  DECIMAL(9,0),
    request_id     VARCHAR(100),
    created_by     VARCHAR(60)    NOT NULL,
    created_at     TIMESTAMP      DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT pk_appeal_letters PRIMARY KEY (letter_id) ENABLE,
    CONSTRAINT fk_letters_claim FOREIGN KEY (claim_id) REFERENCES claims (claim_id) DISABLE
);

-- EXECUTE SCRIPT shield_save_letter('CLM...', 'CLAUDE', 'claude-opus-5-5', '<text>', '<enclosures>', 1200, 900, 'req_...', 'billing_manager');
CREATE OR REPLACE SCRIPT shield_save_letter(p_claim_id, p_source, p_model, p_text, p_enclosures, p_in, p_out,
                                            p_request_id, p_actor) RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "claim_id VARCHAR(12), outcome VARCHAR(10), msg VARCHAR(500), letter_id DECIMAL(18,0), version DECIMAL(4,0)"
    local function finish(outcome, msg, id, v) exit({{p_claim_id, outcome, msg, id or null, v or null}}, COLS) end
    local function nn(v) if v == nil then return null end return v end

    if p_source ~= 'CLAUDE' and p_source ~= 'TEMPLATE' then finish('REJECTED', 'Unknown letter source') end
    if p_text == null or string.len(p_text) < 200 then finish('REJECTED', 'Letter text is empty or too short') end
    local d = query([[SELECT appeal_status FROM denial_history WHERE claim_id = :id]], {id = p_claim_id})
    if #d == 0 then finish('REJECTED', 'No denial on file for this claim') end
    if d[1].APPEAL_STATUS ~= 'NOT_STARTED' and d[1].APPEAL_STATUS ~= 'IN_PROGRESS' then
        finish('REJECTED', 'Appeal is ' .. d[1].APPEAL_STATUS .. '; letters can only be drafted for open denials')
    end
    local v = query([[SELECT COALESCE(MAX(version), 0) + 1 AS v FROM appeal_letters WHERE claim_id = :id]],
                    {id = p_claim_id})[1].V
    query([[INSERT INTO appeal_letters (claim_id, version, letter_source, model, letter_text, enclosures, input_tokens,
                                        output_tokens, request_id, created_by)
            VALUES (:id, :v, :src, :m, :t, :e, :i, :o, :r, :a)]],
          {id = p_claim_id, v = v, src = p_source, m = nn(p_model), t = p_text, e = nn(p_enclosures),
           i = nn(p_in), o = nn(p_out), r = nn(p_request_id), a = p_actor})
    local id = query([[SELECT MAX(letter_id) AS id FROM appeal_letters WHERE claim_id = :id AND version = :v]],
                     {id = p_claim_id, v = v})[1].ID
    finish('OK', 'Saved letter version ' .. tostring(v), id, v)
/

-- EXECUTE SCRIPT shield_appeal_action('CLM...', 'SUBMIT_APPEAL', 'billing_manager', NULL);
CREATE OR REPLACE SCRIPT shield_appeal_action(p_claim_id, p_action, p_actor, p_note) RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    local COLS = "claim_id VARCHAR(12), outcome VARCHAR(10), msg VARCHAR(500)"
    local function finish(outcome, msg) exit({{p_claim_id, outcome, msg}}, COLS) end
    local function nn(v) if v == nil then return null end return v end
    local note = p_note
    if note ~= null then note = (string.gsub(tostring(note), '^%s*(.-)%s*$', '%1')) end
    if note == '' then note = null end

    local d = query([[SELECT appeal_status, CAST(DAYS_BETWEEN(appeal_deadline, CURRENT_DATE) AS DECIMAL(9,0)) AS days_left,
                             CAST(denied_amount AS DOUBLE) AS amt
                      FROM denial_history WHERE claim_id = :id]], {id = p_claim_id})
    if #d == 0 then finish('REJECTED', 'No denial on file for this claim') end
    local st = d[1].APPEAL_STATUS
    if st ~= 'NOT_STARTED' then finish('REJECTED', 'Appeal is already ' .. st) end

    local function log(new_status)
        query([[INSERT INTO claim_actions (claim_id, action_type, field_changed, old_value, new_value, actor, note)
                VALUES (:id, :a, 'appeal_status', 'NOT_STARTED', :n, :actor, :note)]],
              {id = p_claim_id, a = p_action, n = new_status, actor = nn(p_actor) , note = nn(note)})
    end

    if p_action == 'SUBMIT_APPEAL' then
        if d[1].DAYS_LEFT < 0 then
            finish('REJECTED', 'Appeal deadline passed ' .. tostring(-d[1].DAYS_LEFT) .. ' days ago; write off or escalate')
        end
        local l = query([[SELECT COUNT(*) AS n FROM appeal_letters WHERE claim_id = :id]], {id = p_claim_id})
        if l[1].N == 0 then finish('REJECTED', 'Draft and review an appeal letter before submitting') end
        query([[UPDATE denial_history SET appeal_status = 'IN_PROGRESS', appeal_submitted_date = CURRENT_DATE
                WHERE claim_id = :id AND appeal_status = 'NOT_STARTED']], {id = p_claim_id})
        log('IN_PROGRESS')
        finish('OK', 'Appeal submitted; now IN PROGRESS')
    elseif p_action == 'WRITE_OFF' then
        if note == null or string.len(note) < 5 then finish('REJECTED', 'A write-off requires a reason (at least 5 characters)') end
        query([[UPDATE denial_history SET appeal_status = 'WRITTEN_OFF'
                WHERE claim_id = :id AND appeal_status = 'NOT_STARTED']], {id = p_claim_id})
        log('WRITTEN_OFF')
        finish('OK', 'Denial written off')
    end
    finish('REJECTED', 'Unknown action ' .. tostring(p_action))
/
