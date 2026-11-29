-- =====================================================================================
-- Claims Shield — CARC reference (X12 Claim Adjustment Reason Codes used in this dataset)
-- Descriptions follow the X12 CARC list wording (abridged).
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE OR REPLACE TABLE carc_reference (
    carc_code      VARCHAR(8)    NOT NULL,
    description    VARCHAR(200)  NOT NULL,
    category       VARCHAR(30)   NOT NULL,   -- dashboard grouping
    preventable    BOOLEAN       NOT NULL,   -- catchable before submission
    shield_check   VARCHAR(60),              -- which Claims Shield control catches it
    CONSTRAINT pk_carc_reference PRIMARY KEY (carc_code) ENABLE
);

INSERT INTO carc_reference VALUES
 ('CO-197', 'Precertification/authorization/notification/pre-treatment absent',               'Prior auth',        TRUE,  'prior_auth_predictor'),
 ('CO-50',  'Non-covered: not deemed a medical necessity by the payer',                        'Medical necessity', TRUE,  'coding_accuracy_checker + denial_risk_scorer'),
 ('CO-11',  'The diagnosis is inconsistent with the procedure',                                'Coding',            TRUE,  'coding_accuracy_checker'),
 ('CO-4',   'Procedure code is inconsistent with the modifier used, or a required modifier is missing', 'Coding', TRUE,  'coding_accuracy_checker'),
 ('CO-16',  'Claim/service lacks information or has submission/billing error(s)',              'Missing info',      TRUE,  'coding_accuracy_checker + denial_risk_scorer'),
 ('CO-27',  'Expenses incurred after coverage terminated',                                     'Eligibility',       TRUE,  'denial_risk_scorer (eligibility gap)'),
 ('CO-29',  'The time limit for filing has expired',                                           'Timely filing',     TRUE,  'denial_risk_scorer (filing window)');
