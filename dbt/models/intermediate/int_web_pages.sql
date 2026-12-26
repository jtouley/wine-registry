-- What was read on web pages, one row per reading. An extract, an AI's answer and a reading that was taken back are not here.
-- What a page is about is as its last reading has it. Its maker is the producer it names, or the one whose own page it is.
{% set facts = [
    "wine_id", "wine_name", "url", "publisher", "publisher_kind", "read_on", "published_on", "page_vintage",
    "appellation_label", "colour", "grapes", "grape_shares", "abv", "taste_words", "recorded_at",
] %}
select
    reading_id,
    finding_id,
    {% for fact in facts %}
    {{ fact }},
    {% endfor %}
    producer,
    coalesce(json_array_length(windows) > 0, false) as has_windows,
    last_value(about) over one_page as about,
    coalesce(
        last_value({{ clean("producer") }} ignore nulls) over one_page,
        case when publisher_kind = 'producer' then {{ clean("publisher") }} end
    ) as maker
from {{ ref('raw_web_facts') }} as f
where read_as = 'page' and {{ stands("f.taken_back") }}
window
    one_page as (
        partition by finding_id
        order by recorded_at asc, reading_id asc
        rows between unbounded preceding and unbounded following
    )
