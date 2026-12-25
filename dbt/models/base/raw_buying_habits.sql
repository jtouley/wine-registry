-- Generated from contracts/ by `wine-registry codegen --write`. Do not edit.
-- The lake is append-only: when several lines share the key, the latest is the row.
select
    cast(habit_id as VARCHAR) as habit_id,
    cast(statement_id as VARCHAR) as statement_id,
    cast(recorded_at as TIMESTAMP) as recorded_at,
    cast(said_on as DATE) as said_on,
    cast(words as VARCHAR) as words,
    cast(said_by as VARCHAR) as said_by,
    cast(until as DATE) as until,
    cast(part as INTEGER) as part,
    cast(habit as VARCHAR) as habit,
    cast(place as VARCHAR) as place,
    cast(grape as VARCHAR) as grape,
    cast(colour as VARCHAR) as colour,
    cast(is_sparkling as BOOLEAN) as is_sparkling,
    cast(not_known as VARCHAR) as not_known,
    cast(to_confirm as VARCHAR) as to_confirm,
    cast(replaces as VARCHAR[]) as replaces,
    cast(taken_back as BOOLEAN) as taken_back
from {{ staged('raw_buying_habits') }}
qualify row_number() over (partition by habit_id order by recorded_at desc) = 1
