-- What the words of the label tell. Behind the name of the place a colour word is the colour. In a cuvée it can be part of a
-- name, so there it counts alone, or when the place makes that colour ("Clos Blanc" of a place for red is red).
with words as (
    select
        role,
        colour,
        ' ' || word || ' ' as word
    from {{ ref('ontology_label_words') }}
    where role in ('colour', 'sparkling')
)

select
    p.wine_id,
    list(distinct w.colour order by w.colour) filter (
        where contains(p.label, w.word) or p.cuvee = w.word
    ) as label_colours,
    list(distinct w.colour order by w.colour) filter (
        where contains(p.cuvee, w.word) and {{ makes_colour("p.place_colours", "w.colour") }}
    ) as cuvee_colours,
    bool_or(w.role = 'sparkling') as is_sparkling
from {{ ref('int_wine_labels') }} as p
inner join words as w on contains(p.label || p.cuvee, w.word)
group by p.wine_id
