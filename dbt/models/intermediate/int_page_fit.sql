-- How each page fits what the owner and the label say of the name, the place and the colour of its wine, one row per page. One that
-- says another name, place or colour speaks of another wine: nothing of it is used (int_page_readings), and mart_review_queue has
-- `otherwise`. Reference data gives way to a page, so nothing is held against it. For the name the rule is that of
-- web._refuse_another_name in Python: no word of its own in common, and neither is the beginning of the other.
-- What a name of a place means. A country is none of a wine's label, so ontology_names leaves it out.
with nodes as (
    select n.name_norm, a.hierarchy, a.colours, false as is_country
    from {{ staged('ontology_names') }} as n
    inner join {{ ref('dim_appellations') }} as a on a.appellation_id = n.appellation_id
    union all
    select distinct {{ normalise("s.called") }}, a.hierarchy, a.colours, true
    from {{ ref('dim_appellations') }} as a
    cross join unnest(list_append(a.aliases, a.name)) as s (called)
    where a.level = 'country'
),

pages as (
    select
        finding_id,
        any_value(wine_id) as wine_id,
        arg_max({{ clean("appellation_label") }}, recorded_at) filter (where appellation_label is not null) as place,
        arg_max(colour, recorded_at) filter (where colour is not null) as colour,
        arg_max({{ clean("cuvee") }}, recorded_at) filter (where cuvee is not null) as cuvee
    from {{ ref('int_page_makers') }}
    where wine_id is not null and is_of_another is not true
    group by finding_id
),

stated as (
    select
        wine_id, cuvee, classification,
        {% for fact in ["appellation_label", "region_label", "country_label", "colour"] %}
        case when not list_contains(only_in_reference_data, '{{ fact }}') then {{ fact }} end as {{ fact }}{{ "," if not loop.last }}
        {% endfor %}
    from {{ ref('int_wine_claims') }}
),

on_record as (
    select
        s.wine_id,
        s.cuvee,
        coalesce(s.appellation_label, concat_ws(', ', s.region_label, s.country_label)) as place,
        coalesce(
            s.colour,
            {{ colour_in_title(spaced_words("concat_ws(' ', s.cuvee, s.classification)"), "''") }},
            case when len(a.colours) = 1 then a.colours[1] end
        ) as colour,
        list_filter([a.hierarchy, r.hierarchy, k.hierarchy], lambda h: h is not null) as places
    from stated as s
    left join nodes as a on a.name_norm = {{ normalise("s.appellation_label") }}
    left join nodes as r on r.name_norm = {{ normalise("s.region_label") }}
    left join nodes as k on k.name_norm = {{ normalise("s.country_label") }}
)

-- One that is not in the ontology cannot be compared. A place around the one on record contradicts nothing, but tells nothing
-- either, like a country alone.
select
    p.finding_id,
    p.wine_id,
    coalesce(
        not n.is_country and len(list_filter(o.places, lambda h: not starts_with(n.hierarchy || ' → ', h || ' → '))) = 0, true
    ) as names_the_place,
    list_filter([
        case
            when {{ maker_words("p.cuvee") }} <> [] and {{ maker_words("o.cuvee") }} <> []
                and not list_has_any({{ maker_words("p.cuvee") }}, {{ maker_words("o.cuvee") }})
                and not starts_with({{ normalise("p.cuvee") }}, {{ normalise("o.cuvee") }})
                and not starts_with({{ normalise("o.cuvee") }}, {{ normalise("p.cuvee") }})
                then 'the name ' || p.cuvee || ', on record ' || o.cuvee
        end,
        case
            when len(list_filter(o.places, lambda h:
                not starts_with(n.hierarchy || ' → ', h || ' → ') and not starts_with(h || ' → ', n.hierarchy || ' → ')
            )) > 0
                then 'the place ' || p.place || ', on record ' || o.place
            -- An orange wine is made where the white one is, and pages call it white.
            when n.colours <> [] and not list_contains(n.colours, if(o.colour = 'orange', 'white', o.colour))
                then 'the place ' || p.place || ', on record ' || o.colour
        end,
        case
            when p.colour <> o.colour and not list_has_all(['white', 'orange'], [p.colour, o.colour])
                then 'the colour ' || p.colour || ', on record ' || o.colour
        end
    ], lambda other: other is not null) as otherwise
from pages as p
inner join on_record as o on o.wine_id = p.wine_id
left join nodes as n on n.name_norm = {{ normalise("p.place") }}
