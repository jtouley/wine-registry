-- The photos the review queue may ask about, with the bottle each belongs to and what was read on it. Nothing is asked about one that
-- is of no bottle.
with labels as (
    select
        photo_sha256,
        nullif(string_agg(
            concat_ws(' ', vintage, producer, appellation_label, cuvee), '; ' order by label_number asc
        ) filter (where not_wine is null), '') as labels,
        bool_and(not_wine is not null) as shows_no_wine
    from {{ ref('stg_extractions') }}
    group by photo_sha256
)

select
    p.photo_sha256,
    p.photo_role,
    p.extraction_status,
    p.unread_bottles,
    p.near_duplicate_of,
    u.bottle_id,
    u.wine_id,
    l.labels,
    coalesce(l.shows_no_wine, false) as shows_no_wine,
    coalesce(u.is_of_a_drink, false) as is_of_a_drink,
    coalesce(u.is_of_the_gone, false) as is_of_the_gone,
    coalesce(o.is_of_the_gone, false) as is_like_the_gone,
    coalesce(o.is_of_no_bottle, false) as is_like_no_bottle
from {{ ref('stg_photos') }} as p
left join {{ ref('int_photo_uses') }} as u on p.photo_sha256 = u.photo_sha256
left join {{ ref('int_photo_uses') }} as o on p.near_duplicate_of = o.photo_sha256
left join labels as l on p.photo_sha256 = l.photo_sha256
where not coalesce(u.is_of_no_bottle, false)
