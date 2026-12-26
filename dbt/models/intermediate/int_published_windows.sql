-- The drinking windows that others published for a wine, side by side: from the earliest first year to the latest last one,
-- with the years that all of them share as the peak. A voice counts once however many pages quote it; when two pages quote one
-- note with other years, both stand. When two share no year at all, or one page has two of the same voice, none is used:
-- why_unused says so, and window_note and mart_review_queue name them.
with each_once as (
    select *
    from {{ ref('int_published_voices') }}
    qualify row_number() over (
            partition by wine_id, who, first_year, last_year
            order by
                is_one_of_two desc, stated_on desc nulls last, recorded_at desc,
                url asc, stated_by asc, voice asc, worked_out_from asc
        ) = 1
)

select
    wine_id,
    [min(first_year), max(first_year), min(last_year), max(last_year)] as span,
    case
        when bool_or(is_one_of_two)
            then
                'one page has two windows of '
                || {{ names_of("list(distinct stated_by order by stated_by) filter (where is_one_of_two)") }}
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
        '; ' order by first_year, last_year, stated_by, url, who
    ) as said
from each_once
group by wine_id
