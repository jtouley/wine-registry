-- Wines known only from bottles that were entered by mistake, or from tastings that were taken back: they never were one.
with named as (
    select
        e.wine_id,
        not exists (select 1 from {{ ref('int_bottle_events') }} as b where b.bottle_id = e.bottle_id) as is_mistaken
    from {{ ref('raw_bottle_events') }} as e
    where e.wine_id is not null
    union all by name
    select
        wine_id,
        coalesce(taken_back, false) as is_mistaken
    from {{ ref('raw_tasting_notes') }}
    where wine_id is not null
)

select wine_id
from named
group by wine_id
having bool_and(is_mistaken)
