-- What was read on pages that count for the wine they were looked up for. An extract, an AI's answer and a reading that was
-- taken back are none of them, and what a page is about is as its last reading has it. A wine whose bottle was entered by
-- mistake is not on record any more, and the year of one can have been put right since. One row per reading: for each fact,
-- take the last one that gives it.
with pages as (
    select
        * exclude (about),
        last_value(about) over (
            partition by finding_id order by recorded_at rows between unbounded preceding and unbounded following
        ) as about
    from {{ ref('raw_web_facts') }}
    where read_as = 'page' and taken_back is not true
)

select p.*
from pages as p
left join {{ ref('int_wine_claims') }} as c on c.wine_id = p.wine_id
where
    p.about in ('this_wine', 'any_vintage')
    and (
        p.wine_id is null
        or (c.wine_id is not null and (p.page_vintage is null or p.page_vintage is not distinct from c.vintage))
    )
