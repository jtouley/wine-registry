-- The bottles that somebody entered by mistake, and when that was said last. There never was one of them, whatever else the log says
-- of it.
select
    bottle_id,
    max(wine_id) as wine_id,
    max(recorded_at) filter (where event_type = 'entered_by_mistake') as taken_back_at
from {{ ref('raw_bottle_events') }}
group by bottle_id
having bool_or(event_type = 'entered_by_mistake')
