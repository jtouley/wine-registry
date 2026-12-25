-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(photo_sha256 as VARCHAR) as photo_sha256,
    cast(photo_label as INTEGER) as photo_label,
    cast(purpose as VARCHAR) as purpose,
    cast(recorded_at as TIMESTAMP) as recorded_at
from {{ staged('raw_label_purposes') }}
qualify row_number() over (partition by photo_sha256, photo_label order by recorded_at desc) = 1
