CREATE SCHEMA IF NOT EXISTS variantlab_demo;

CREATE TABLE IF NOT EXISTS variantlab_demo.assignments (
    experiment_key text NOT NULL,
    user_id text NOT NULL,
    variant text NOT NULL,
    exposed_at timestamptz NOT NULL,
    device text,
    channel text
);

CREATE TABLE IF NOT EXISTS variantlab_demo.events (
    experiment_key text NOT NULL,
    event_id text NOT NULL,
    user_id text NOT NULL,
    event_name text NOT NULL,
    event_at timestamptz NOT NULL,
    value numeric(18, 4)
);

CREATE INDEX IF NOT EXISTS variantlab_demo_assignments_key ON variantlab_demo.assignments(experiment_key, exposed_at);
CREATE INDEX IF NOT EXISTS variantlab_demo_events_key ON variantlab_demo.events(experiment_key, event_at);

CREATE OR REPLACE VIEW variantlab_demo.ab_assignments AS
SELECT experiment_key, user_id, variant, exposed_at, device, channel
FROM variantlab_demo.assignments;

CREATE OR REPLACE VIEW variantlab_demo.ab_events AS
SELECT experiment_key, event_id, user_id, event_name, event_at, value
FROM variantlab_demo.events;

INSERT INTO variantlab_demo.assignments
SELECT 'checkout_example', v.*
FROM (VALUES
    ('u1','A','2026-11-01T10:00:00Z'::timestamptz,'Web','Search'),
    ('u2','A','2026-11-01T10:00:00Z'::timestamptz,'Android','Direct'),
    ('u3','B','2026-11-01T10:00:00Z'::timestamptz,'Web','Search'),
    ('u4','B','2026-11-01T10:00:00Z'::timestamptz,'Android','Direct')
) AS v(user_id, variant, exposed_at, device, channel)
WHERE NOT EXISTS (SELECT 1 FROM variantlab_demo.assignments WHERE experiment_key = 'checkout_example');

INSERT INTO variantlab_demo.events
SELECT 'checkout_example', v.*
FROM (VALUES
    ('e1','u1','product_view','2026-11-01T10:05:00Z'::timestamptz,NULL::numeric),
    ('e2','u1','purchase','2026-11-01T10:15:00Z'::timestamptz,1200),
    ('e3','u2','product_view','2026-11-01T10:05:00Z'::timestamptz,NULL),
    ('e4','u3','product_view','2026-11-01T10:05:00Z'::timestamptz,NULL),
    ('e5','u3','add_to_cart','2026-11-01T10:10:00Z'::timestamptz,NULL),
    ('e6','u3','begin_checkout','2026-11-01T10:13:00Z'::timestamptz,NULL),
    ('e7','u3','purchase','2026-11-01T10:15:00Z'::timestamptz,1700),
    ('e8','u4','product_view','2026-11-01T10:05:00Z'::timestamptz,NULL),
    ('e9','u4','purchase','2026-11-01T10:15:00Z'::timestamptz,1400)
) AS v(event_id, user_id, event_name, event_at, value)
WHERE NOT EXISTS (SELECT 1 FROM variantlab_demo.events WHERE experiment_key = 'checkout_example');
