-- The grapes stated for each wine: ids of ontology/grapes.yaml in the order given, and the names it does not know. A name
-- the photo cut short counts when it can only be one grape, as in ontology.grape_id.
with stated as (
    select wine_id, unnest(grapes) as name, generate_subscripts(grapes, 1) as place
    from {{ ref('int_wine_claims') }}
),

named as (
    select s.wine_id, coalesce(g.grape_id, c.grape_id) as grape_id, {{ clean("s.name") }} as name, min(s.place) as place
    from stated as s
    left join {{ staged('ontology_grape_names') }} as g on g.name_norm = {{ normalise("s.name") }}
    left join {{ staged('ontology_cut_grape_names') }} as c on g.grape_id is null and c.name_norm = {{ normalise("s.name") }}
    group by all
),

-- Two names of one grape count once, at the first place.
grapes as (
    select
        wine_id, grape_id, case when grape_id is null then name end as unknown_name, min(place) as place,
        arg_min(name, place) as name
    from named
    group by all
)

select
    wine_id,
    coalesce(list(grape_id order by place) filter (where grape_id is not null), []) as grape_ids,
    coalesce(list(unknown_name order by place) filter (where unknown_name is not null), []) as unknown_names,
    -- The grape, spelled as it was stated first, when it was the only one. Several describe a blend, also when they were
    -- stated in one text ("Shiraz, Grenache"): the name of a grape has letters only.
    case
        when count(name) = 1 and regexp_full_match(any_value(name), '[\p{L}\p{M} .''’-]+') then any_value(name)
    end as only_name
from grapes
group by wine_id
