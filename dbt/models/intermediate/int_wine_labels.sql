-- What the label of each wine says, as words, beside what its place and its grapes are known to be. A wine whose appellation
-- does not resolve is here too, with a null appellation_id.
select
    c.wine_id,
    r.appellation_id,
    o.country as region_country,
    c.colour as stated_colour,
    c.colour_on_a_page,
    c.has_grapes_of_a_page,
    c.is_sparkling as stated_sparkling,
    ' ' || coalesce({{ normalise("c.appellation_label") }}, '') || ' ' as label,
    ' ' || {{ normalise("concat_ws(' ', c.cuvee, c.classification)") }} || ' ' as cuvee,
    {{ spaced_words("concat_ws(' ', c.appellation_label, c.cuvee, c.classification)") }} as title,
    coalesce(n.colours, []) as place_colours,
    coalesce(g.grape_ids, []) as stated_grapes,
    coalesce(g.unknown_names, []) as unknown_grapes,
    -- The usual grapes of the place: only where its rules prescribe grapes, and never for a stated one that the ontology does
    -- not know.
    case when unknown_grapes = [] and n.prescribed_grapes <> [] then n.grapes else [] end as place_grapes,
    case when c.soil is not null then [c.soil] else coalesce(n.soils, []) end as soils
from {{ ref('int_wine_facts') }} as c
left join {{ ref('int_wine_appellations') }} as r on c.wine_id = r.wine_id
left join {{ ref('ontology_appellations') }} as n on r.appellation_id = n.appellation_id
left join {{ ref('int_wine_grapes') }} as g on c.wine_id = g.wine_id
left join {{ ref('ontology_names') }} as m on m.name_norm = {{ normalise("c.region_label") }}
left join {{ ref('ontology_appellations') }} as o on m.appellation_id = o.appellation_id
