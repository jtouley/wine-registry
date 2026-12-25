-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(origin_id as VARCHAR) as origin_id,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(about_kind as VARCHAR) as about_kind,
    cast(about as VARCHAR) as about,
    cast(came_by as VARCHAR) as came_by,
    cast(words as VARCHAR) as words,
    cast(taken_back as BOOLEAN) as taken_back
from {{ staged('raw_bottle_origins') }}
qualify row_number() over (partition by origin_id order by recorded_at desc) = 1
