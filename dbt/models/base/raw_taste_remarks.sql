-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(remark_id as VARCHAR) as remark_id,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(said_on as DATE) as said_on,
    cast(kind as VARCHAR) as kind,
    cast(words as VARCHAR) as words,
    cast(about_kind as VARCHAR) as about_kind,
    cast(about as VARCHAR[]) as about,
    cast(about_name as VARCHAR) as about_name,
    cast(any_vintage as BOOLEAN) as any_vintage,
    cast(occasion as VARCHAR) as occasion,
    cast(meant_for as VARCHAR) as meant_for,
    cast(replaces as VARCHAR) as replaces,
    cast(taken_back as BOOLEAN) as taken_back
from {{ staged('raw_taste_remarks') }}
qualify row_number() over (partition by remark_id order by recorded_at desc) = 1
