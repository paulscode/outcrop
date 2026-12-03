-- The Access page's list and `outcrop auth` count the request log per client: an address, or an IPv6 address's /64
-- (policy.addr_key), since one device can take any address in its /64.  Kept with each row as it is written, so SQLite
-- groups by it; rows written before have none, and count under their address.
ALTER TABLE requests ADD COLUMN client_key TEXT;

-- Every column that list reads, so it reads the week it shows from this index alone, in order, and never the rows
-- (the log keeps 90 days; through requests_started, a week of a million refused requests took tens of seconds)
CREATE INDEX requests_access ON requests(started_at, auth, route_class, token_id, auth_reason, client_key, client_ip, app);
