-- The statements on buying that hold (taste.habits.standing in Python has the same rule): not taken back, and not replaced by
-- one that counts. Of each family the latest counts.
with standing as (
    select s.statement_id
    from {{ ref('int_buying_statements') }} as s
    inner join {{ ref('int_buying_families') }} as f on s.statement_id = f.statement_id
    where not exists (select 1 from {{ ref('int_buying_links') }} as l where l.earlier = s.statement_id)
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
from {{ ref('raw_buying_habits') }} as s
inner join standing as h on s.statement_id = h.statement_id
left join {{ ref('dim_appellations') }} as p on s.place = p.appellation_id
where {{ stands("s") }}
