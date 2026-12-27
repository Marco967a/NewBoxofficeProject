-- Settimane che mancano e che non si possono recuperare (ComingSoon non ha archivio, Wayback non le ha).
-- L'health check le segnala come "note" e non come buchi da risolvere. week_start e' il giovedi della settimana.
CREATE TABLE IF NOT EXISTS known_gaps (
    source_name TEXT NOT NULL,
    territory TEXT NOT NULL DEFAULT 'IT',
    week_start DATE NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_name, territory, week_start)
);
