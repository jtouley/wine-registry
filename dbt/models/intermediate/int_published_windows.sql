-- The drinking windows that others published for a wine, side by side: from the earliest first year to the latest last one,
-- with the years that all of them share as the peak. Each voice counts by its latest word, once however many pages quote it;
-- when two pages quote one note with other years, or give no day, both stand. A producer's "three to nine years" is counted
-- from the vintage. When two share no year at all, none is used, and mart_review_queue names them.
with pages as (
    select * from {{ ref('int_page_readings') }}
    where windows is not null and wine_id is not null
    qualify row_number() over (partition by finding_id order by recorded_at desc) = 1
),

voices as (
    select
        p.wine_id,
        c.vintage,
        {{ clean("v.said ->> '$.stated_by'") }} as stated_by,
        {{ normalise("v.said ->> '$.stated_by'") }} as who,
        v.said ->> '$.voice' as voice,
        {{ clean("v.said ->> '$.worked_out_from'") }} as worked_out_from,
        coalesce(try_cast(v.said ->> '$.stated_on' as date), p.published_on) as stated_on,
        coalesce(try_cast(v.said ->> '$.first_year' as integer), c.vintage + try_cast(v.said ->> '$.first_after' as integer))
            as first_year,
        coalesce(try_cast(v.said ->> '$.last_year' as integer), c.vintage + try_cast(v.said ->> '$.last_after' as integer))
            as last_year,
        p.url,
        p.recorded_at
    from pages as p
    inner join {{ ref('int_wine_claims') }} as c on c.wine_id = p.wine_id and c.vintage is not null
    cross join unnest(try_cast(p.windows as json[])) as v (said)
),

latest as (
    select *
    from voices
    -- A window that opens before the vintage is of another wine, or misread.
    where first_year >= vintage and last_year >= first_year
    qualify
        (stated_on is null or stated_on = max(stated_on) over (partition by wine_id, who))
        and row_number() over (
            partition by wine_id, who, first_year, last_year order by stated_on desc nulls last, recorded_at desc, url
        ) = 1
)

select
    wine_id,
    [min(first_year), max(first_year), min(last_year), max(last_year)] as span,
    max(first_year) > min(last_year) as is_disputed,
    array_to_string(list_distinct(list(stated_by)).list_sort(), ', ') as published_by,
    string_agg(
        first_year || ' to ' || last_year || ' ('
        || concat_ws(
            ', ',
            stated_by,
            voice,
            coalesce(strftime(stated_on, '%Y'), 'undated'),
            'worked out from "' || worked_out_from || '"',
            url
        ) || ')',
        '; ' order by first_year, last_year, stated_by, url
    ) as said
from latest
group by wine_id
