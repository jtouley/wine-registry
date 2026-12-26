-- One computer took the bottle back, and what another one wrote after that says that it was drunk, or that it arrived.
with entries as (
    select
        bottle_id,
        recorded_at,
        event_type as what
    from {{ ref('raw_bottle_events') }}
    where event_type in ('acquired', 'opened', 'consumed', 'gifted', 'corked', 'flawed_premox', 'flawed_other')
    union all by name
    select
        bottle_id,
        recorded_at,
        'a tasting' as what
    from {{ ref('raw_tasting_notes') }} as n
    where {{ stands("n") }}
)

select
    m.bottle_id,
    m.wine_id,
    string_agg(e.what, ', ' order by e.recorded_at asc, e.what asc) as entries
from {{ ref('int_mistaken_bottles') }} as m
inner join entries as e on m.bottle_id = e.bottle_id and m.taken_back_at < e.recorded_at
group by m.bottle_id, m.wine_id
