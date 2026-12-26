-- What each photo is of, by all that was recorded with it.
with uses as (
    select
        photo_sha256,
        'purpose' as what,
        purpose in ('past', 'elsewhere', 'drinking') as is_a_drink
    from {{ ref('raw_label_purposes') }}
    union all by name
    select
        photo_sha256,
        'record' as what
    from {{ ref('raw_wine_records') }}
    union all by name
    select
        e.photo_sha256,
        case when m.bottle_id is null then 'event' else 'event of a mistake' end as what,
        e.event_type = 'acquired' as is_an_arrival
    from {{ ref('raw_bottle_events') }} as e
    left join {{ ref('int_mistaken_bottles') }} as m on e.bottle_id = m.bottle_id
    union all by name
    select
        photo_sha256,
        'tasting without a bottle' as what
    from {{ ref('raw_tasting_notes') }}
    where bottle_id is null
    union all by name
    -- Every photo a bottle ever had.
    select
        s.photo_sha256,
        'bottle' as what,
        coalesce(w.is_here, false) as is_here
    from {{ ref('int_bottle_states') }} as s
    inner join {{ ref('int_bottles') }} as b on s.bottle_id = b.bottle_id
    left join {{ ref('int_bought_wines') }} as w on b.wine_id = w.wine_id
    union all by name
    select
        photo_sha256,
        'latest of a bottle' as what,
        bottle_id,
        wine_id
    from {{ ref('int_bottles') }}
)

select
    photo_sha256,
    -- Of a wine they drank that added no bottle, and of which something was recorded. One that came with one more remark is on no
    -- tasting: that one has a photo of its own, or none.
    coalesce(bool_and(is_a_drink), false)
    and bool_or(what in ('record', 'event', 'event of a mistake'))
    and not coalesce(bool_or(is_an_arrival), false) as is_of_a_drink,
    -- It led only to a bottle that was entered by mistake, or to a wine that never was in the cellar.
    (is_of_a_drink or bool_or(what in ('event of a mistake', 'tasting without a bottle')))
    and not bool_or(what = 'event') as is_of_no_bottle,
    -- Of bottles, now or before, whose wines have no bottle left.
    not coalesce(bool_or(is_here), true) as is_of_the_gone,
    -- The bottle it belongs to, when it is only one.
    case when count(bottle_id) = 1 then min(bottle_id) end as bottle_id,
    case when count(bottle_id) = 1 then min(wine_id) end as wine_id
from uses
where photo_sha256 is not null
group by photo_sha256
