-- How each bottle came to the person, as they said it: what was said of the bottle, else of its wine, else of its winery;
-- of several, the latest. A bottle they said nothing about is not here.
with wines as (
    select wine_id, display_name, {{ normalise("producer") }} as producer from {{ ref('int_wine_enriched') }}
)

select
    b.bottle_id,
    b.wine_id,
    w.display_name,
    o.came_by,
    o.about_kind as said_of,
    o.words,
    o.recorded_at
from {{ ref('int_bottle_states') }} as b
inner join wines as w on w.wine_id = b.wine_id
inner join {{ ref('raw_bottle_origins') }} as o
    on case o.about_kind
        when 'bottle' then o.about = b.bottle_id
        when 'wine' then o.about = b.wine_id
        else {{ normalise("o.about") }} = w.producer
    end
where b.is_current and not o.taken_back
qualify row_number() over (
    partition by b.bottle_id
    order by list_position(['bottle', 'wine', 'winery'], o.about_kind), o.recorded_at desc, o.origin_id
) = 1
