-- How each page fits what the owner and the label say of the place and the colour of its wine, one row per page. One that says
-- another place or another colour speaks of another wine: nothing of it is used (int_page_readings), and mart_review_queue has
-- `otherwise`.
with pages as (
    select
        finding_id,
        min(wine_id) as wine_id,
        arg_max({{ clean("appellation_label") }}, (recorded_at, reading_id, {{ clean("appellation_label") }})) as place,
        arg_max(colour, (recorded_at, reading_id, colour)) as colour
    from {{ ref('int_page_makers') }}
    where wine_id is not null and not is_of_another
    group by finding_id
)

-- One that is not in the ontology cannot be compared. A place around the one on record contradicts nothing, but tells nothing
-- either, like a country alone.
select
    p.finding_id,
    p.wine_id,
    coalesce(
        not n.is_country
        and len(list_filter(o.places, lambda h: not starts_with(n.hierarchy || ' → ', h || ' → '))) = 0,
        true
    ) as names_the_place,
    list_filter([
        case
            when
                len(list_filter(
                    o.places, lambda h: not starts_with(n.hierarchy || ' → ', h || ' → ')
                    and not starts_with(h || ' → ', n.hierarchy || ' → ')
                )) > 0
                then 'the place ' || p.place || ', on record ' || o.place
            when
                n.colours <> []
                and not list_contains(n.colours, {{ made_of("o.colour") }})
                then 'the place ' || p.place || ', on record ' || o.colour
        end,
        case
            when {{ made_of("p.colour") }} <> {{ made_of("o.colour") }}
                then 'the colour ' || p.colour || ', on record ' || o.colour
        end
    ], lambda other: other is not null) as otherwise
from pages as p
inner join {{ ref('int_wine_places') }} as o on p.wine_id = o.wine_id
left join {{ ref('int_place_names') }} as n on n.name_norm = {{ normalise("p.place") }}
