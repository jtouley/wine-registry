-- What was read on pages that count for the wine they were looked up for. A page of another producer's wine is none of them
-- (int_page_makers), nor is one that says another place or colour (int_page_fit). One row per reading: for each fact, take the
-- last one that gives it.
{% set facts = [
    "reading_id", "finding_id", "wine_id", "wine_name", "url", "publisher", "publisher_kind", "read_on", "published_on",
    "about", "page_vintage", "is_of_its_year", "producer", "appellation_label", "colour", "grapes", "grape_shares", "abv",
    "has_windows", "taste_words", "recorded_at",
] %}
select
    {% for fact in facts %}
    r.{{ fact }},
    {% endfor %}
    coalesce(f.names_the_place, true) as names_the_place,
    r.has_windows and r.wine_id is not null and row_number() over (
        partition by r.finding_id, r.has_windows, r.wine_id is null order by r.recorded_at desc, r.reading_id desc
    ) = 1 as gives_the_windows,
    r.taste_words is not null and row_number() over (
        partition by r.finding_id, r.taste_words is null order by r.recorded_at desc, r.reading_id desc
    ) = 1 as gives_the_taste_words
from {{ ref('int_page_makers') }} as r
left join {{ ref('int_page_fit') }} as f on r.finding_id = f.finding_id
where not r.is_of_another and coalesce(f.otherwise, []) = []
