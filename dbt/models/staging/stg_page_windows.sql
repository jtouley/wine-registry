-- One row per drinking window that a reading of a page states, as it states it: its years, or how many years after the
-- vintage. A year or a day that is none is empty.
with stated as (
    select
        reading_id,
        unnest(try_cast(windows as json[])) as said,
        generate_subscripts(try_cast(windows as json[]), 1) as place
    from {{ ref('raw_web_facts') }}
)

select
    reading_id,
    place,
    replace({{ clean("said ->> '$.stated_by'") }}, '"', '''') as stated_by,
    {{ normalise("said ->> '$.stated_by'") }} as who,
    said ->> '$.voice' as voice,
    {{ clean("said ->> '$.worked_out_from'") }} as worked_out_from,
    try_cast(said ->> '$.stated_on' as date) as said_on,
    said ->> '$.first_year' is null as is_counted,
    try_cast(said ->> '$.first_year' as integer) as opens_in,
    try_cast(said ->> '$.last_year' as integer) as closes_in,
    try_cast(said ->> '$.first_after' as integer) as opens_after,
    try_cast(said ->> '$.last_after' as integer) as closes_after
from stated
