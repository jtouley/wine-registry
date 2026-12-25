-- What pages say of the taste of a wine. The extract of a search result or an AI's answer is no page, and never takes the place
-- of one. A page that was read more than once keeps the words read last, also when a later reading was after something else;
-- what the page is about is as the last reading has it.
with pages as (
    select
        *,
        last_value(about) over (
            partition by finding_id order by recorded_at rows between unbounded preceding and unbounded following
        ) as about_at_last
    from {{ ref('raw_web_facts') }}
    where read_as = 'page' and taken_back is not true
),

described as (
    select * from pages
    where about_at_last in ('this_wine', 'any_vintage') and taste_words is not null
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
where
    -- A wine whose bottle was entered by mistake is not on record any more, and the year of one can have been put right.
    d.wine_id is null
    or (w.wine_id is not null and (d.page_vintage is null or d.page_vintage is not distinct from w.vintage))
