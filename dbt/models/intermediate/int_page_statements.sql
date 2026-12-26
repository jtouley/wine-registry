-- What each page that counts says of its wine, one row per fact and page: of a page that was read more than once, the last
-- reading that gives the fact. `said` is the fact in words, `alike` what two pages that say the same have in common, and
-- place_in_line how strong the page is: the producer's own pages go before all others. Grapes change with the year, so of them
-- a page of the wine's own year goes before one that names none, whoever wrote it.
{% set facts = ["producer", "appellation_label", "colour", "abv", "grapes", "grape_shares"] %}
with read as (
    select
        r.wine_id,
        r.finding_id,
        r.reading_id,
        r.recorded_at,
        r.abv,
        b.names,
        b.shares,
        b.knows_all_grapes,
        {{ clean("r.publisher") }} || ', ' || r.url as page,
        case when r.publisher_kind = 'producer' then 0 else 1 end as place_in_line,
        case when r.is_of_its_year then page else page || ', names no year' end as page_of_grapes,
        case when r.is_of_its_year then place_in_line else place_in_line + 2 end as place_of_grapes,
        {{ clean("r.producer") }} as said_producer,
        coalesce(
            nullif(array_to_string(list_sort({{ maker_words("r.producer") }}), ' '), ''), {{ name_key("r.producer") }}
        ) as alike_producer,
        case when r.names_the_place then {{ clean("r.appellation_label") }} end as said_appellation_label,
        coalesce(n.appellation_id, {{ normalise("r.appellation_label") }}) as alike_appellation_label,
        r.colour as said_colour,
        r.colour as alike_colour,
        case when r.is_of_its_year then cast(r.abv as varchar) end as said_abv,
        '' as alike_abv,
        array_to_string(b.names, ', ') as said_grapes,
        array_to_string(map_keys(b.shares), ',') as alike_grapes,
        case when r.is_of_its_year and b.has_shares then b.said end as said_grape_shares,
        alike_grapes as alike_grape_shares
    from {{ ref('int_page_readings') }} as r
    left join {{ ref('int_page_blends') }} as b on r.reading_id = b.reading_id
    left join {{ ref('ontology_names') }} as n on n.name_norm = {{ normalise("r.appellation_label") }}
    where r.wine_id is not null
)

{% for fact in facts %}
select
    wine_id,
    finding_id,
    recorded_at,
    '{{ fact }}' as fact,
    said_{{ fact }} as said,
    alike_{{ fact }} as alike,
    {{ "place_of_grapes" if fact == "grapes" else "place_in_line" }} as place_in_line,
    {{ "page_of_grapes" if fact == "grapes" else "page" }} as page,
    abv,
    names,
    shares,
    knows_all_grapes
from read
where said_{{ fact }} is not null
qualify row_number() over (partition by finding_id order by recorded_at desc, reading_id desc) = 1
{{ "union all by name" if not loop.last }}
{% endfor %}
