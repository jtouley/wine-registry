-- The drinking windows that others published for a wine, side by side: from the earliest first year to the latest last one,
-- with the years that all of them share as the peak. Each voice counts by its latest word, once however many pages quote it;
-- when two pages quote one note with other years, or give no day, both stand. A producer's "three to nine years" is counted
-- from the vintage. When two share no year at all, or one page has two of the same voice, none is used: why_unused says so, and
-- window_note and mart_review_queue name them.
with pages as (
    select * from {{ ref('int_page_readings') }}
    where len(try_cast(windows as json[])) > 0 and wine_id is not null
    qualify row_number() over (partition by finding_id order by recorded_at desc) = 1
),

voices as (
    select
        p.wine_id,
        p.finding_id,
        c.vintage,
        replace({{ clean("v.said ->> '$.stated_by'") }}, '"', '''') as stated_by,
        {{ normalise("v.said ->> '$.stated_by'") }} as who,
        v.said ->> '$.voice' as voice,
        {{ clean("v.said ->> '$.worked_out_from'") }} as worked_out_from,
        coalesce(try_cast(v.said ->> '$.stated_on' as date), p.published_on) as stated_on,
        v.said ->> '$.first_year' is null as is_counted,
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
    qualify stated_on is null or stated_on = max(stated_on) over (partition by wine_id, who)
),

side_by_side as (
    select
        *,
        min(first_year) over one_page <> max(first_year) over one_page or min(last_year) over one_page <> max(last_year) over one_page
            as is_one_of_two
    from latest
    window one_page as (partition by wine_id, who, finding_id, stated_on)
),

each_once as (
    select *
    from side_by_side
    qualify row_number() over (
        partition by wine_id, who, first_year, last_year order by is_one_of_two desc, stated_on desc nulls last, recorded_at desc, url
    ) = 1
)

select
    wine_id,
    [min(first_year), max(first_year), min(last_year), max(last_year)] as span,
    case
        when bool_or(is_one_of_two)
            then 'one page has two windows of ' || {{ names_of("list(distinct stated_by order by stated_by) filter (where is_one_of_two)") }}
        when max(first_year) > min(last_year) then 'they share no year'
    end as why_unused,
    {{ names_of("list(distinct stated_by order by stated_by)") }} as published_by,
    string_agg(
        first_year || ' to ' || last_year || ' ('
        || concat_ws(
            ', ',
            '"' || stated_by || '"',
            voice,
            coalesce(strftime(stated_on, '%Y'), 'undated'),
            case when is_counted then 'counted from the vintage' end,
            'worked out from "' || worked_out_from || '"',
            url
        ) || ')',
        '; ' order by first_year, last_year, stated_by, url
    ) as said
from each_once
group by wine_id
