-- Statements that replace each other are one family: when two computers replaced the same one, or went on from there. By hand,
-- because one can have been replaced any number of times. A link to a statement that was taken back joins nothing.
with recursive linked (statement_id, recorded_at, other) as (
    select
        statement_id,
        recorded_at,
        statement_id as other
    from {{ ref('int_buying_statements') }}
    union
    select
        k.statement_id,
        k.recorded_at,
        s.statement_id as other
    from linked as k
    inner join {{ ref('int_buying_links') }} as l on k.other in (l.later, l.earlier)
    inner join {{ ref('int_buying_statements') }} as s on s.statement_id in (l.later, l.earlier)
)

select
    statement_id,
    min(other) as family,
    min(recorded_at) as recorded_at
from linked
group by statement_id
