-- What the pages that count say about each wine, one row per fact and page: only those of the strongest kind that speaks of the
-- fact (int_page_statements). Where pages of one kind contradict each other, none of them gives the fact (is_disputed), and
-- mart_review_queue names them. A rounded number contradicts nobody.
with shares as (
    select
        p.wine_id,
        p.place_in_line,
        s.entry.key as grape,
        max(s.entry.value) - min(s.entry.value) as gap
    from {{ ref('int_page_statements') }} as p
    cross join unnest(map_entries(p.shares)) as s (entry)
    where p.fact = 'grape_shares'
    group by p.wine_id, p.place_in_line, s.entry.key
)

select
    p.wine_id,
    p.finding_id,
    p.recorded_at,
    p.fact,
    p.said,
    p.page,
    p.abv,
    p.names,
    p.shares,
    p.knows_all_grapes,
    case p.fact
        when 'abv'
            then max(p.abv) over alike_pages - min(p.abv) over alike_pages > {{ var("web_facts")["abv_may_differ"] }}
        else
            min(p.alike) over alike_pages <> max(p.alike) over alike_pages
            or (
                p.fact = 'grape_shares'
                and exists (
                    select 1
                    from shares as s
                    where
                        s.wine_id = p.wine_id
                        and s.place_in_line = p.place_in_line
                        and s.gap > {{ var("web_facts")["shares_may_differ"] }}
                )
            )
    end as is_disputed
from {{ ref('int_page_statements') }} as p
window alike_pages as (partition by p.wine_id, p.fact, p.place_in_line)
qualify p.place_in_line = min(p.place_in_line) over (partition by p.wine_id, p.fact)
