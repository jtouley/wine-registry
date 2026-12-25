-- The readings that speak of a wine and its year by what they say of themselves, and whose wine each page speaks of: the producer
-- it names, or the one whose own page it is. A page of another producer's wine is no page of this one (is_of_another). Its
-- producer shares no word with the one on record, by the rule of web.is_another_maker in Python; and while nobody stated one,
-- two pages that name two producers cannot both be right, so neither counts. mart_review_queue names them. A line that breaks a
-- rule of today is no page either (ingest/page_rules.py).
with pages as (
    select
        * exclude (about),
        last_value(about) over one_page as about,
        coalesce(
            last_value({{ clean("producer") }} ignore nulls) over one_page,
            case when publisher_kind = 'producer' then {{ clean("publisher") }} end
        ) as maker
    from {{ ref('raw_web_facts') }}
    where
        read_as = 'page' and taken_back is not true
        and reading_id not in (select reading_id from {{ staged('web_facts_refused') }})
    window one_page as (
        partition by finding_id order by recorded_at rows between unbounded preceding and unbounded following
    )
),

-- A wine whose bottle was entered by mistake is not on record any more, and the year of one can have been put right since.
of_this_year as (
    select p.*, {{ maker_words("p.maker") }} as theirs, {{ maker_words("c.producer") }} as ours
    from pages as p
    left join {{ ref('int_wine_claims') }} as c on c.wine_id = p.wine_id
    where
        p.about = 'any_vintage' and (p.wine_id is null or c.wine_id is not null)
        or p.about = 'this_wine' and (p.wine_id is null or (c.wine_id is not null and p.page_vintage is not distinct from c.vintage))
),

several_makers as (
    select distinct one.wine_id
    from of_this_year as one
    inner join of_this_year as other on other.wine_id = one.wine_id
    where one.theirs <> [] and other.theirs <> [] and not list_has_any(one.theirs, other.theirs)
)

select
    p.* exclude (theirs, ours),
    p.theirs <> [] and case
        when p.ours <> [] then not list_has_any(p.theirs, p.ours)
        else p.wine_id in (select wine_id from several_makers)
    end as is_of_another
from of_this_year as p
