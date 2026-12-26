-- The bottles that somebody entered by mistake. There never was one of them, whatever else the log says of it.
select distinct bottle_id
from {{ ref('raw_bottle_events') }}
where event_type = 'entered_by_mistake'
