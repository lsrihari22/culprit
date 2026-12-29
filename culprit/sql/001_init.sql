CREATE TABLE series (
    id      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner   text NOT NULL,  -- a service, or "caller>callee"
    signal  text NOT NULL,
    UNIQUE (owner, signal)
);

-- One row per series and 10-second bucket. Values only ever get added to, so several consumers can write the same row.
CREATE TABLE samples (
    series_id integer NOT NULL REFERENCES series (id),
    bucket    bigint NOT NULL,  -- unix seconds
    total     double precision NOT NULL,
    n         double precision NOT NULL,
    PRIMARY KEY (series_id, bucket)
) WITH (fillfactor = 80);
CREATE INDEX samples_bucket ON samples USING brin (bucket) WITH (pages_per_range = 32);

-- How far each Kafka partition has been stored. Updated in the same transaction as the samples.
CREATE TABLE progress (
    topic       text NOT NULL,
    partition   integer NOT NULL,
    next_offset bigint NOT NULL,
    end_offset  bigint NOT NULL DEFAULT 0,  -- how far it goes. If that is further, there are unread messages
    last_bucket bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (topic, partition)
);

CREATE TABLE incidents (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title       text NOT NULL,
    source      text NOT NULL CHECK (source IN ('detector', 'alert')),
    started_at  bigint NOT NULL,
    detected_at bigint NOT NULL,
    resolved_at bigint,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    report      jsonb,
    explanation jsonb  -- written by a language model, if one is set up and someone asked for it
);
CREATE INDEX incidents_open ON incidents (started_at) WHERE resolved_at IS NULL;

-- Alerts that belong to an incident. Alertmanager repeats itself, so the key keeps one alert from counting twice.
CREATE TABLE alerts (
    key         text PRIMARY KEY,
    incident_id integer NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    title       text NOT NULL,
    started_at  bigint NOT NULL,
    resolved_at bigint
);
CREATE INDEX alerts_incident ON alerts (incident_id);

-- Lets the API push changes to open pages, whichever process made them.
CREATE FUNCTION announce_incident() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('incidents', NEW.id::text);
    RETURN NULL;
END $$;
CREATE TRIGGER incidents_changed AFTER INSERT OR UPDATE ON incidents
    FOR EACH ROW EXECUTE FUNCTION announce_incident();
