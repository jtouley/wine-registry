-- When each event and each tasting was first written. A line can be written again under its id, and the base models keep the
-- last one: a bottle that was drunk, and corked as they say later, was faulty from the start.
select
    'event' as kind,
    event_id as id,
    min(recorded_at) as noted_at
from {{ staged('raw_bottle_events') }}
group by event_id
union all by name
select
    'tasting' as kind,
    note_id as id,
    min(recorded_at) as noted_at
from {{ staged('raw_tasting_notes') }}
group by note_id
