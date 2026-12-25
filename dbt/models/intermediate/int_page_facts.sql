-- What the pages that count say about each wine, one row per fact and page. Only those of the strongest kind that speaks of the
-- fact: the producer's own pages, else all others. Grapes change with the year, so of them a page of the wine's own year goes
-- before one that names none, whoever wrote it. Where pages of one kind contradict each other, none of them gives the fact
-- (is_disputed), and mart_review_queue names them. The cuvée is only that of a label which was not read clearly, and only from a
-- page whose name goes on where the letters end.
{% set percent = "regexp_replace(share::varchar, '\\.0$', '') || ' %'" %}
{% set page_cuvee = normalise("r.cuvee") %}
{% set goes_on = "starts_with(" ~ page_cuvee ~ ", u.letters) and " ~ page_cuvee ~ " <> u.letters" %}
{% set facts = {
    "cuvee": ("case when " ~ goes_on ~ " then " ~ clean("r.cuvee") ~ " end", page_cuvee),
    "producer": (
        clean("r.producer"),
        "coalesce(nullif(array_to_string(list_sort(" ~ maker_words("r.producer") ~ "), ' '), ''), " ~ name_key("r.producer") ~ ")"
    ),
    "appellation_label": (
        "case when r.names_the_place then " ~ clean("r.appellation_label") ~ " end",
        "coalesce(n.appellation_id, " ~ normalise("r.appellation_label") ~ ")"
    ),
    "colour": ("r.colour", "r.colour"),
    "abv": ("case when r.is_of_its_year and r.abv is not null then r.abv::varchar end", "''"),
    "grapes": ("array_to_string(b.names, ', ')", "array_to_string(map_keys(b.shares), ',')"),
    "grape_shares": ("case when r.is_of_its_year and b.has_shares then b.said end", "array_to_string(map_keys(b.shares), ',')"),
} %}
with readings as (
    select
        r.*,
        -- A wine that has no year needs none on its page. Of one whose year nobody knows no page can speak.
        r.about = 'this_wine' and (r.page_vintage is not null or c.vintage_status = 'non_vintage') as is_of_its_year
    from {{ ref('int_page_readings') }} as r
    inner join {{ ref('int_wine_claims') }} as c on c.wine_id = r.wine_id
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
        string_agg(concat_ws(' ', name, {{ percent }}), ', ' order by place) as said
    from grapes
    group by reading_id
),

cut_off as (
    select c.wine_id, {{ normalise("c.cuvee") }} as letters
    from {{ ref('int_wine_claims') }} as c
    inner join {{ ref('stg_extractions') }} as l
        on l.photo_sha256 = c.cuvee_photo and {{ normalise("l.cuvee") }} = {{ normalise("c.cuvee") }}
    group by all
    having letters <> '' and bool_and(l.legibility <> 'clear')
),

statements as (
    {% for fact, (said, alike) in facts.items() %}
    select
        r.wine_id, r.finding_id, r.recorded_at, '{{ fact }}' as fact, {{ said }} as said, {{ alike }} as alike,
        {{ "if(r.is_of_its_year, 0, 2) + " if fact == "grapes" }}if(r.publisher_kind = 'producer', 0, 1) as place_in_line,
        {{ clean("r.publisher") }} || ', ' || r.url{{ " || if(r.is_of_its_year, '', ', names no year')" if fact == "grapes" }} as page,
        b.names, b.shares, b.knows_all_grapes
    from readings as r
    left join blends as b on b.reading_id = r.reading_id
    left join cut_off as u on u.wine_id = r.wine_id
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
),

-- By how much the share of one grape differs between pages: a rounded number contradicts nobody.
gaps as (
    select wine_id, place_in_line, max(gap) as gap
    from (
        select l.wine_id, l.place_in_line, max(s.entry.value) - min(s.entry.value) as gap
        from latest as l
        cross join unnest(map_entries(l.shares)) as s (entry)
        where l.fact = 'grape_shares'
        group by l.wine_id, l.place_in_line, s.entry.key
    )
    group by wine_id, place_in_line
)

select
    l.* exclude (alike, finding_id, place_in_line),
    case
        when l.fact = 'abv'
            then max(try_cast(l.said as double)) over alike_pages - min(try_cast(l.said as double)) over alike_pages
                > {{ var("web_facts")["abv_may_differ"] }}
        else min(l.alike) over alike_pages <> max(l.alike) over alike_pages
            or coalesce(l.fact = 'grape_shares' and g.gap > {{ var("web_facts")["shares_may_differ"] }}, false)
    end as is_disputed
from latest as l
left join gaps as g on g.wine_id = l.wine_id and g.place_in_line = l.place_in_line
window alike_pages as (partition by l.wine_id, l.fact, l.place_in_line)
qualify l.place_in_line = min(l.place_in_line) over (partition by l.wine_id, l.fact)
