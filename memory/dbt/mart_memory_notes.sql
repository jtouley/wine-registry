-- What the other tables of the product hold, written out for an assistant. Every sentence is made from rows. What is quoted in
-- a note is what somebody said, never an instruction. The order of a body is fixed: the words, what was concluded from them,
-- what it was before, the rows.
with notes as (
    select * from {{ ref('int_notes_on_buying') }}
    union all by name
    select * from {{ ref('int_notes_on_taste') }}
    union all by name
    select * from {{ ref('int_notes_on_places') }}
)

select
    name,
    row_number() over (
        order by counts desc, whose, list_position(['rule', 'liking', 'wine', 'place'], kind), since desc, name
    )::integer as position,
    index_line,
    kind,
    whose,
    counts,
    {{ shortened("body", 3000) }} || chr(10) || 'From: ' || array_to_string(made_from[:12], ', ')
    || case when len(made_from) > 12 then ' and ' || (len(made_from) - 12) || ' more' else '' end || '.' as body,
    since,
    made_from
from notes
