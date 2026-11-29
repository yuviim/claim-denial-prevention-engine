-- =====================================================================================
-- Claims Shield — structured service logs + Kafka streaming ingest
--
-- SHIELD_LOG      : one row per service event (dash app, stream processor, LLM calls, MCP, scoring)
--                   with duration, tokens and cost, plus a JSON details column. Queryable + charted.
-- STREAM_INGEST   : lineage for every claim that arrived over Kafka (topic/partition/offset -> batch)
-- shield_log_event          : the only write path into SHIELD_LOG for app/stream users
-- shield_score_stream_batch : scores one ingested micro-batch in-database (same lib.score as the queue)
--                             and returns the decisions for the stream processor to publish
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE TABLE IF NOT EXISTS shield_log (
    log_id       DECIMAL(18,0) IDENTITY NOT NULL,
    ts           TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    service      VARCHAR(30)   NOT NULL,   -- dash-app | stream-processor | claim-simulator | llm | ask-mcp | scoring
    log_level    VARCHAR(8)    NOT NULL,   -- DEBUG | INFO | WARN | ERROR
    event        VARCHAR(60)   NOT NULL,
    claim_id     VARCHAR(12),
    actor        VARCHAR(60),
    duration_ms  DECIMAL(12,1),
    tokens_in    DECIMAL(12,0),
    tokens_out   DECIMAL(12,0),
    cost_usd     DECIMAL(12,6),
    details      VARCHAR(20000),           -- JSON
    CONSTRAINT pk_shield_log PRIMARY KEY (log_id) ENABLE
);

CREATE TABLE IF NOT EXISTS stream_ingest (
    claim_id       VARCHAR(12)   NOT NULL,
    batch_id       VARCHAR(40)   NOT NULL,
    topic          VARCHAR(100)  NOT NULL,
    kafka_partition DECIMAL(6,0) NOT NULL,
    kafka_offset   DECIMAL(18,0) NOT NULL,
    event_ts       TIMESTAMP,                -- when the producer created the event
    ingested_at    TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT pk_stream_ingest PRIMARY KEY (claim_id) ENABLE
);

-- EXECUTE SCRIPT shield_log_event('dash-app', 'INFO', 'letter_drafted', 'CLM...', 'billing_manager', 8123, 1500, 900, 0.024, '{...}');
CREATE OR REPLACE SCRIPT shield_log_event(p_service, p_level, p_event, p_claim_id, p_actor, p_duration_ms,
                                          p_tokens_in, p_tokens_out, p_cost_usd, p_details) RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    local levels = {DEBUG = true, INFO = true, WARN = true, ERROR = true}
    local lvl = p_level
    if lvl == null or not levels[lvl] then lvl = 'INFO' end
    local function nn(v) if v == nil then return null end return v end
    query([[INSERT INTO shield_log (service, log_level, event, claim_id, actor, duration_ms, tokens_in, tokens_out,
                                    cost_usd, details)
            VALUES (:s, :l, :e, :c, :a, :d, :ti, :to, :cu, :j)]],
          {s = nn(p_service) or 'unknown', l = lvl, e = nn(p_event) or 'event', c = nn(p_claim_id), a = nn(p_actor),
           d = nn(p_duration_ms), ti = nn(p_tokens_in), to = nn(p_tokens_out), cu = nn(p_cost_usd),
           j = nn(p_details)})
    exit({{1}}, "logged DECIMAL(1,0)")
/

-- EXECUTE SCRIPT shield_score_stream_batch('b-20261129-101500-0001');
CREATE OR REPLACE SCRIPT shield_score_stream_batch(p_batch_id) RETURNS TABLE AS
    query([[OPEN SCHEMA STARTER_KIT]])
    import('STARTER_KIT.SHIELD_LIB', 'lib')
    lib.score('claim_id IN (SELECT claim_id FROM stream_ingest WHERE batch_id = :v)', {v = p_batch_id})
    local r = query([[
        SELECT s.claim_id, CAST(s.risk_score AS DOUBLE) AS risk_score, s.risk_band, s.recommended_action,
               s.coding_verdict, CAST(s.pa_probability AS DOUBLE) AS pa_probability,
               JSON_VALUE(s.top_factors, '$[0].label') AS top_factor, s.override_reason, s.model_version,
               c.payer_id, c.cpt_code, CAST(c.amount AS DOUBLE) AS amount
        FROM claim_scores s JOIN claims c ON c.claim_id = s.claim_id
        WHERE s.claim_id IN (SELECT claim_id FROM stream_ingest WHERE batch_id = :v)]], {v = p_batch_id})
    local out = {}
    for i = 1, #r do
        out[i] = {r[i].CLAIM_ID, r[i].RISK_SCORE, r[i].RISK_BAND, r[i].RECOMMENDED_ACTION, r[i].CODING_VERDICT,
                  r[i].PA_PROBABILITY, r[i].TOP_FACTOR, r[i].OVERRIDE_REASON, r[i].MODEL_VERSION, r[i].PAYER_ID,
                  r[i].CPT_CODE, r[i].AMOUNT}
    end
    exit(out, "claim_id VARCHAR(12), risk_score DOUBLE, risk_band VARCHAR(10), recommended_action VARCHAR(12), coding_verdict VARCHAR(4), pa_probability DOUBLE, top_factor VARCHAR(100), override_reason VARCHAR(200), model_version VARCHAR(20), payer_id VARCHAR(20), cpt_code VARCHAR(5), amount DOUBLE")
/
