-- What pages say of the taste of a wine. A page that was read more than once keeps the words read last, also when a later
-- reading was after something else.
with described as (
    select * from {{ ref('int_page_readings') }}
    where taste_words is not null
    qualify row_number() over (partition by finding_id order by recorded_at desc) = 1
)

select
    d.finding_id,
    d.wine_id,
    coalesce(w.display_name, d.wine_name) as wine_name,
    d.page_vintage as vintage,
    d.taste_words,
    d.url,
    d.publisher,
    d.publisher_kind,
    d.read_on
from described as d
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = d.wine_id
