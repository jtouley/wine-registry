-- Colour, sparkling or still, grapes and soils of every wine: what was stated, else what its label says, else what its
-- appellation implies (int_wine_colours, int_wine_labels).
with own_colour as (
    -- The usual grapes cover every colour of the appellation: a still white or red keeps those of its own.
    select
        l.wine_id,
        list(a.grape_id order by a.place) as grape_ids
    from {{ ref('int_wine_labels') }} as l
    inner join {{ ref('int_wine_colours') }} as k on l.wine_id = k.wine_id
    cross join unnest(l.place_grapes) with ordinality as a (grape_id, place)
    inner join {{ ref('ontology_grapes') }} as g on a.grape_id = g.grape_id
    where not k.is_sparkling and k.colour <> 'rose' and g.colour = {{ made_of("k.colour") }}
    group by l.wine_id
)

select
    l.wine_id,
    l.appellation_id,
    k.colour,
    k.colour_basis,
    k.is_sparkling,
    k.told_sparkling,
    l.stated_grapes as grapes,
    case when l.stated_grapes <> [] then [] else coalesce(o.grape_ids, l.place_grapes) end as usual_grapes,
    case
        when l.stated_grapes <> [] then 'stated'
        when l.place_grapes <> [] then 'appellation'
        else 'unknown'
    end as grapes_basis,
    l.unknown_grapes,
    b.grape_id as label_blend,
    l.soils
from {{ ref('int_wine_labels') }} as l
inner join {{ ref('int_wine_colours') }} as k on l.wine_id = k.wine_id
left join own_colour as o on l.wine_id = o.wine_id
left join {{ ref('int_wine_label_blends') }} as b on l.wine_id = b.wine_id
