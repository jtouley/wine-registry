-- The grape that each variety means, as the sources of the outside wines write it, with its words.
with varieties as (
    select
        variety,
        {{ normalise("variety") }} as name_norm
    from {{ ref('corpus') }}
    where variety is not null
    group by variety
)

select
    v.variety,
    {{ spaced_words("v.variety") }} as spaced,
    {{ words_of("v.variety") }} as words,
    g.grape_id,
    coalesce(g.colour, g.colour_in_reviews) as grape_colour
from varieties as v
left join {{ ref('ontology_grape_names') }} as n on v.name_norm = n.name_norm
left join {{ ref('ontology_grapes') }} as g on n.grape_id = g.grape_id
