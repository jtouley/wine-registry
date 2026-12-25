-- The statements on buying that hold (buying.standing in Python has the same rule): not taken back, and not replaced by one
-- that holds and is confirmed. Of two that replace the same one, from two computers, the later counts.
with said as (
    select * from {{ ref('raw_buying_habits') }} where not taken_back
),

statements as (
    select statement_id, any_value(replaces) as replaces, max(recorded_at) as recorded_at
    from said
    where to_confirm is null
    group by statement_id
),

latest as (
    select statement_id
    from statements
    qualify row_number() over (partition by coalesce(replaces, statement_id) order by recorded_at desc, statement_id desc) = 1
)

select
    s.habit_id,
    s.statement_id,
    s.said_on,
    s.words,
    s.said_by,
    s.habit,
    s.place,
    p.name as place_name,
    s.grape,
    s.colour,
    s.is_sparkling,
    s.to_confirm
from said as s
left join {{ ref('dim_appellations') }} as p on p.appellation_id = s.place
where
    s.statement_id not in (select replaces from statements where replaces is not null)
    and (s.to_confirm is not null or s.statement_id in (select statement_id from latest))
