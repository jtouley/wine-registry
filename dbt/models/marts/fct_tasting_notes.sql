-- The wine is the one the bottle is known to hold now, so correcting a bottle corrects its notes. A note about a bottle
-- that is not on record waits in mart_review_queue.
select
    n.* exclude (recorded_at),
    b.wine_id
from {{ ref('raw_tasting_notes') }} as n
inner join {{ ref('int_bottle_states') }} as b on b.bottle_id = n.bottle_id and b.is_current
