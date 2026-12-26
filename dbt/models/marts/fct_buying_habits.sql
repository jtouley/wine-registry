-- The statements on buying that hold (taste.habits.standing in Python has the same rule): not taken back, and not replaced by
-- one that counts. Of each family the latest counts.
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
inner join {{ ref('int_buying_standing') }} as h on s.statement_id = h.statement_id
left join {{ ref('dim_appellations') }} as p on s.place = p.appellation_id
where {{ stands("s") }}
