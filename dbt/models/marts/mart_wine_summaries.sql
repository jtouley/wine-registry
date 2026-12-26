-- One portrait for each wine on record, here, on order or gone, with what is usual for its kind (macros/portrait.sql).
with whole as (
    {{ portrait_whole(
        ref('int_portrait_subjects'), ref('int_portrait_levels'), ref('int_portrait_said'), ref('int_portrait_apart')
    ) }}
)

select
    subject_id as wine_id,
    vintage,
    level,
    reviews,
    pages,
    pages_without_year,
    year_from,
    year_to,
    said,
    disagrees,
    apart_level,
    apart_reviews,
    apart_year_from,
    apart_year_to,
    sets_apart
from whole
