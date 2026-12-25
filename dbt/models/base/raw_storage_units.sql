-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(record_id as VARCHAR) as record_id,
    cast(storage_unit as VARCHAR) as storage_unit,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(storage_name as VARCHAR) as storage_name,
    cast(storage_temp_c as DOUBLE) as storage_temp_c
from {{ staged('raw_storage_units') }}
qualify row_number() over (partition by record_id order by recorded_at desc) = 1
