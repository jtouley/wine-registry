-- The statements on buying that hold (taste.habits.standing in Python has the same rule): not taken back, and not replaced by
-- one that counts. Statements that replace each other are one family: when two computers replaced the same one, or went on
-- from there, the latest counts.
with recursive said as (
    select * from {{ ref('raw_buying_habits') }} where not taken_back
),

statements as (
    select
        statement_id,
        max(recorded_at) as recorded_at,
        bool_and(to_confirm is null) as counts,
        any_value(replaces) as replaces
    from said
    group by statement_id
),

links as (
    select l.later, l.earlier
    from (select statement_id as later, unnest(replaces) as earlier from statements where counts) as l
    inner join statements as s on s.statement_id = l.earlier
),

linked (statement_id, other) as (
    select statement_id, statement_id as other from statements
    union
    select k.statement_id, case when l.later = k.other then l.earlier else l.later end as other
    from linked as k
    inner join links as l on k.other in (l.later, l.earlier)
),

families as (
    select statement_id, min(other) as family from linked group by statement_id
),

standing as (
    select s.statement_id
    from statements as s
    inner join families as f on f.statement_id = s.statement_id
    where s.statement_id not in (select earlier from links)
    qualify row_number() over (partition by f.family order by s.recorded_at desc, s.statement_id desc) = 1
)

select
    s.habit_id,
    s.statement_id,
    s.said_on,
    s.words,
    s.said_by,
    s.until,
    s.part,
    s.position,
    s.habit,
    s.place,
    p.name as place_name,
    s.grape,
    s.colour,
    s.is_sparkling,
    s.not_known,
    s.confirmed_on,
    s.to_confirm
from said as s
inner join standing as h on h.statement_id = s.statement_id
left join {{ ref('dim_appellations') }} as p on p.appellation_id = s.place
