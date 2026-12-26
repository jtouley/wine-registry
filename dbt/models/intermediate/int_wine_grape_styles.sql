-- The style of the grape that speaks for each wine, in its colour: that of the first stated grape with one. When none is
-- known, the label may name a kind of blend, such as a Meritage. When nobody stated any either, the place may tell how the
-- wine ages (_implied in ontology.py); it never stands in for a stated grape the ontology does not know. And a rosé or an
-- orange wine has at least the one style of its colour, whatever it is of. told_by marks each as what it is.
{% set fields = axes() + [
    "drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years", "decant_minutes", "glass", "text_sha",
    "serve_temp_min_c", "serve_temp_max_c",
] %}
with grapes as (
    select
        w.wine_id,
        g.grape_id,
        g.place,
        'grape' as told_by
    from {{ ref('int_wine_traits') }} as w
    cross join unnest(w.grapes) with ordinality as g (grape_id, place)
    where w.grapes_basis = 'stated'
    union all by name
    select
        wine_id,
        label_blend as grape_id,
        1 as place,
        'label' as told_by
    from {{ ref('int_wine_traits') }}
    where label_blend is not null
    union all by name
    select
        w.wine_id,
        i.grape_id,
        1 as place,
        'appellation' as told_by
    from {{ ref('int_wine_traits') }} as w
    inner join {{ ref('ontology_implied_grapes') }} as i on w.appellation_id = i.appellation_id and w.colour = i.colour
    where w.grapes_basis <> 'stated' and w.unknown_grapes = [] and w.label_blend is null
    union all by name
    select
        w.wine_id,
        m.grape_id,
        'colour' as told_by
    from {{ ref('int_wine_traits') }} as w
    inner join {{ ref('ontology_made_as') }} as m on w.colour = m.colour
)

select
    w.wine_id,
    w.told_sparkling,
    g.told_by,
    s.scope_id,
    s.colour{% for field in fields %},
    s.{{ field }}{% endfor %}
from {{ ref('int_wine_traits') }} as w
inner join grapes as g on w.wine_id = g.wine_id
inner join {{ ref('ontology_styles') }} as s
    on s.scope = 'grape' and g.grape_id = s.scope_id and w.colour = s.colour
where {{ alike_in_bubbles("s", "w") }}
qualify row_number() over (partition by w.wine_id order by g.place asc nulls last, s.scope_id asc) = 1
