-- The bottles that were found faulty, and since when. What was said of one says nothing about its wine, unless it was said on
-- an earlier day, before anybody found a fault: of a bottle that was good on the first evening only the rest had turned.
-- `said_of_the_fault` is that rule, for a tasting as for a remark.
with first_lines as (
    -- An event can be written again: a bottle that was drunk, and corked as they say later. It was faulty from the start.
    select
        event_id,
        min(recorded_at) as noted_at
    from {{ staged('raw_bottle_events') }}
    group by event_id
)

select
    b.bottle_id,
    f.noted_at,
    cast({{ local("coalesce(b.occurred_at, f.noted_at)") }} as date) as found_on,
    cast({{ local("b.first_opened_at") }} as date) as opened_on
from {{ ref('int_bottle_states') }} as b
inner join first_lines as f on b.event_id = f.event_id
where b.event_type in ('corked', 'flawed_premox', 'flawed_other')
