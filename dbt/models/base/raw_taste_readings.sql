-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(aspect_id as VARCHAR) as aspect_id,
    cast(reading_id as VARCHAR) as reading_id,
    cast(remark_id as VARCHAR) as remark_id,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(instructions as VARCHAR) as instructions,
    cast(aspect_kind as VARCHAR) as aspect_kind,
    cast(term as VARCHAR) as term,
    cast(heard as VARCHAR) as heard,
    cast(name_is as VARCHAR) as name_is,
    cast(amount as VARCHAR) as amount,
    cast(than as VARCHAR) as than,
    cast(feeling as VARCHAR) as feeling,
    cast(strength as VARCHAR) as strength,
    cast(sureness as VARCHAR) as sureness,
    cast(quote as VARCHAR) as quote,
    cast(part_of as VARCHAR) as part_of
from {{ staged('raw_taste_readings') }}
qualify row_number() over (partition by aspect_id order by recorded_at desc) = 1
