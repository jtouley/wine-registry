-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(lookup_id as VARCHAR) as lookup_id,
    cast(capability as VARCHAR) as capability,
    cast(options_json as JSON) as options_json,
    cast(outcome as VARCHAR) as outcome,
    cast(response_json as JSON) as response_json,
    cast(wine_id as VARCHAR) as wine_id,
    cast(credits_used as DOUBLE) as credits_used,
    cast(fetched_at as TIMESTAMP) as fetched_at
from read_parquet('{{ var("staged") }}/raw_vivino_lookups.parquet')
qualify row_number() over (partition by lookup_id order by fetched_at desc) = 1
