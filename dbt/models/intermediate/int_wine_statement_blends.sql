-- The grapes of a wine as one line names them, whatever they are written like. The strongest line that names any counts.
select
    wine_id,
    strength,
    recorded_at,
    list(grape order by place) as named,
    count(share) > 0 as has_shares,
    strength = min(strength) over (partition by wine_id) as counts
from {{ ref('int_wine_statement_grapes') }}
group by wine_id, strength, recorded_at
