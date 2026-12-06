-- An app asks to switch the server's model (POST /v1/outcrop/switch, docs/CHAT-API.md): the gateway writes the request
-- here once it passes the rules, and the console, which runs every switch, takes it within a second
-- (console/schedules.py SwitchRequests), checks the rules again with the gateway, and starts it or refuses it.

CREATE TABLE switch_requests (
    id          INTEGER PRIMARY KEY,
    preset      TEXT NOT NULL,                    -- the preset to switch to
    from_preset TEXT,                             -- the one that ran when it asked
    token_id    TEXT NOT NULL,                    -- the token that asked (the switch is recorded as by token:<id>)
    at          REAL NOT NULL,                    -- when it asked
    state       TEXT NOT NULL DEFAULT 'waiting',  -- waiting | taken | started | refused | failed | expired
    taken_at    REAL,                             -- when the console took it
    reason      TEXT                              -- refused or expired: why (busy, others_recent, switching, ...)
);
CREATE INDEX switch_requests_state ON switch_requests(state, id);
