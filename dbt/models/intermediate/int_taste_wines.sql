-- The wines on record that each remark is about: that of the bottle or the wine it names, and with any_vintage those of every
-- year. That a bottle was entered by mistake takes back nothing of what they said about its wine.
with names as (
    select
        wine_id,
        concat_ws(
            '|',
            {{ normalise("producer") }},
            {{ normalise("cuvee") }},
            coalesce(appellation_id, {{ normalise("appellation_label") }}),
            colour
        ) as wine
    from {{ ref('int_wine_enriched') }}
),

bottles as (
    select
        e.bottle_id,
        coalesce(min(b.wine_id), arg_max(e.wine_id, (e.recorded_at, e.wine_id))) as wine_id
    from {{ ref('raw_bottle_events') }} as e
    left join {{ ref('int_bottles') }} as b on e.bottle_id = b.bottle_id
    group by e.bottle_id
)

select
    r.remark_id,
    b.wine_id
from {{ ref('int_taste_lines') }} as r
cross join unnest(r.about) as a (bottle_id)
inner join bottles as b on a.bottle_id = b.bottle_id
where r.about_kind = 'bottle'
union all by name
select
    r.remark_id,
    a.wine_id
from {{ ref('int_taste_lines') }} as r
cross join unnest(r.about) as a (wine_id)
where r.about_kind = 'wine'
union all by name
select
    r.remark_id,
    other.wine_id
from {{ ref('int_taste_lines') }} as r
cross join unnest(r.about) as a (wine_id)
inner join names as own on a.wine_id = own.wine_id
inner join names as other on own.wine = other.wine
where r.any_vintage
