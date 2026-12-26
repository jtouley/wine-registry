-- The drinking windows that others published for a wine and its vintage, one row for each who states one on a page. Each voice
-- counts by its latest word; when it gives no day, all stand. A producer's "three to nine years" is counted from the vintage.
-- is_one_of_two: the page has two different windows of the same voice, so none can be believed.
with latest as (
    select
        p.wine_id,
        p.finding_id,
        p.url,
        p.recorded_at,
        v.stated_by,
        v.who,
        v.voice,
        v.worked_out_from,
        v.is_counted,
        coalesce(v.said_on, p.published_on) as stated_on,
        coalesce(v.opens_in, c.vintage + v.opens_after) as first_year,
        coalesce(v.closes_in, c.vintage + v.closes_after) as last_year
    from {{ ref('int_page_readings') }} as p
    inner join {{ ref('stg_page_windows') }} as v on p.reading_id = v.reading_id
    inner join {{ ref('int_wine_claims') }} as c on p.wine_id = c.wine_id
    -- A window that opens before the vintage is of another wine, or misread.
    where p.gives_the_windows and first_year >= c.vintage and last_year >= first_year
    qualify stated_on is null or stated_on = max(stated_on) over (partition by p.wine_id, v.who)
)

select
    *,
    min(first_year) over one_page <> max(first_year) over one_page
    or min(last_year) over one_page <> max(last_year) over one_page as is_one_of_two
from latest
window one_page as (partition by wine_id, who, finding_id, stated_on)
