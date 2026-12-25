-- What the pages that count say about each wine, one row per fact and page. Only those of the strongest kind that speaks of the
-- fact: the producer's own pages, else all others. Where these contradict each other, none of them gives the fact
-- (is_disputed), and mart_review_queue names them.
{% set percent = "regexp_replace(share::varchar, '\\.0$', '') || ' %'" %}
{% set of_its_year = "r.about = 'this_wine' and " %}
{% set facts = {
    "producer": (clean("r.producer"), normalise("r.producer")),
    "appellation_label": (clean("r.appellation_label"), "coalesce(n.appellation_id, " ~ normalise("r.appellation_label") ~ ")"),
    "colour": ("r.colour", "r.colour"),
    "abv": ("case when " ~ of_its_year ~ "r.abv is not null then r.abv::varchar end", "''"),
    "grapes": ("array_to_string(b.names, ', ')", "array_to_string(map_keys(b.shares), ',')"),
    "grape_shares": ("case when " ~ of_its_year ~ "b.has_shares then b.said end", "b.rounded"),
} %}
with readings as (
    select * from {{ ref('int_page_readings') }} where wine_id is not null
),

-- Two names of one grape are one. When one of them has no share, how much there is of it is not known.
grapes as (
    select
        reading_id, key, min(place) as place, arg_min(name, place) as name, bool_and(is_known) as is_known,
        case when count(share) = count(*) then sum(share) end as share
    from (
        select
            r.reading_id, {{ clean("r.name") }} as name, r.place, r.grape_shares[r.place] as share,
            coalesce(g.grape_id, {{ normalise("r.name") }}) as key, g.grape_id is not null as is_known
        from (
            select reading_id, grape_shares, unnest(grapes) as name, generate_subscripts(grapes, 1) as place from readings
        ) as r
        left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("r.name") }}
    )
    group by reading_id, key
),

blends as (
    select
        reading_id,
        list(name order by place) as names,
        map(list(key order by key), list(share order by key)) as shares,
        count(share) > 0 as has_shares,
        bool_and(is_known) as knows_all_grapes,
        string_agg(concat_ws(' ', name, {{ percent }}), ', ' order by place) as said,
        string_agg(concat_ws(' ', key, round(share)), ',' order by key) as rounded
    from grapes
    group by reading_id
),

statements as (
    {% for fact, (said, alike) in facts.items() %}
    select
        r.wine_id, r.finding_id, r.recorded_at, '{{ fact }}' as fact, {{ said }} as said, {{ alike }} as alike,
        r.publisher_kind = 'producer' as is_the_producers, {{ clean("r.publisher") }} || ', ' || r.url as page,
        b.names, b.shares, b.knows_all_grapes
    from readings as r
    left join blends as b on b.reading_id = r.reading_id
    left join {{ staged('ontology_names') }} as n on n.name_norm = {{ normalise("r.appellation_label") }}
    {{ "union all" if not loop.last }}
    {% endfor %}
),

-- Of a page that was read more than once, the last reading that gives the fact.
latest as (
    select *
    from statements
    where said is not null
    qualify row_number() over (partition by finding_id, fact order by recorded_at desc) = 1
)

select
    * exclude (alike, finding_id),
    case
        when fact = 'abv'
            then max(try_cast(said as double)) over alike_pages - min(try_cast(said as double)) over alike_pages
                > {{ var("web_facts")["abv_may_differ"] }}
        else min(alike) over alike_pages <> max(alike) over alike_pages
    end as is_disputed
from latest
window alike_pages as (partition by wine_id, fact, is_the_producers)
qualify is_the_producers = bool_or(is_the_producers) over (partition by wine_id, fact)
