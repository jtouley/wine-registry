-- What pages say of the taste of a wine, as evidence for its portrait beside the reviews. A page of another year is not among
-- them (int_page_makers), and one that names no year speaks of the wine's own.
with codes as (
    {{ review_codes(ref('int_page_terms'), var("page_mentions")) }}
)

select
    d.wine_id as subject_id,
    'year' as level,
    d.finding_id as source_id,
    d.page_vintage as vintage,
    coalesce(list(c.code order by c.code) filter (where c.code is not null), []) as codes
from {{ ref('int_page_readings') }} as d
inner join {{ ref('int_portrait_subjects') }} as s on d.wine_id = s.subject_id
left join codes as c on d.finding_id = c.reference_id
where d.gives_the_taste_words
group by d.wine_id, d.finding_id, d.page_vintage
