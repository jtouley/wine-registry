-- The readings that speak of a wine and its year by what they say of themselves, and whether they are of another producer's
-- wine (is_of_another): then a page is no page of this one. Its producer shares no word with the one on record, by the rule of
-- web.is_another_maker in Python; and while nobody stated one, two pages that name two producers cannot both be right, so
-- neither counts. mart_review_queue names them.
-- A wine whose bottle was entered by mistake is not on record any more, and the year of one can have been put right since.
{% set facts = [
    "reading_id", "finding_id", "wine_id", "wine_name", "url", "publisher", "publisher_kind", "read_on", "published_on",
    "about", "page_vintage", "producer", "maker", "appellation_label", "colour", "grapes", "grape_shares", "abv", "has_windows",
    "taste_words", "recorded_at",
] %}
with of_this_year as (
    select
        {% for fact in facts %}
        p.{{ fact }},
        {% endfor %}
        {{ maker_words("p.maker") }} as theirs,
        {{ maker_words("c.producer") }} as ours,
        -- A wine that has no year needs none on its page. Of one whose year nobody knows no page can speak.
        coalesce(p.about = 'this_wine' and (p.page_vintage is not null or c.vintage_status = 'non_vintage'), false)
            as is_of_its_year
    from {{ ref('int_web_pages') }} as p
    left join {{ ref('int_wine_claims') }} as c on p.wine_id = c.wine_id
    where
        p.about in ('this_wine', 'any_vintage')
        and (
            p.wine_id is null
            or (c.wine_id is not null and (p.page_vintage is null or p.page_vintage is not distinct from c.vintage))
        )
)

select
    {% for fact in facts %}
    p.{{ fact }},
    {% endfor %}
    p.is_of_its_year,
    p.theirs <> []
    and case
        when p.ours <> [] then not list_has_any(p.theirs, p.ours)
        else exists (
                select 1
                from of_this_year as one
                inner join of_this_year as other on one.wine_id = other.wine_id
                where
                    one.wine_id = p.wine_id
                    and one.theirs <> []
                    and other.theirs <> []
                    and not list_has_any(one.theirs, other.theirs)
            )
    end as is_of_another
from of_this_year as p
