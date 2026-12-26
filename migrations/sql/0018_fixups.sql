-- F5 fixup: include "delegate_fbs_stocks": true in bridge_connections.sync_options_json DEFAULT.

SET lock_timeout = '3s';

ALTER TABLE bridge_connections
    ALTER COLUMN sync_options_json
    SET DEFAULT '{"sync_cogs": true, "sync_fbo_stocks": true, "sync_realization": true, "sync_opex_expenses": true, "sync_supply_planning": true, "sync_pim_catalog": true, "delegate_fbs_stocks": true}'::jsonb;
