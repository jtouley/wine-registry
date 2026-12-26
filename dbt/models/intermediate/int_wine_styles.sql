-- What the style of each wine implies: that of its appellation in its colour, else that of the grape that speaks for it
-- (int_wine_grape_styles), field by field. whose_years names the stated grape, where the grapes as they were stated don't make
-- that plain.
-- It says nothing about a wine from a place that makes another kind of wine than its grapes suggest (unlike_grape: sweet,
-- fortified or aged under flor).
{% set curve = ["drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years"] %}
select
    w.wine_id,
    {% for field in axes() + ["decant_minutes", "glass", "text_sha"] %}
    coalesce(a.{{ field }}, g.{{ field }}) as {{ field }},
    {% endfor %}
    case
        when coalesce(a.{{ axes() | join(", a.") }}) is not null then 'appellation'
        when coalesce(g.{{ axes() | join(", g.") }}) is not null then g.told_by
    end as structure_basis,
    -- Years after the vintage: ready, peak starts, peak ends, drink by. A curve is taken whole or not at all.
    a.{{ curve | join(" + a.") }} is not null as place_has_a_curve,
    case
        when place_has_a_curve then 'appellation'
        when g.{{ curve | join(" + g.") }} is not null then g.told_by
    end as curve_source,
    case
        when place_has_a_curve then [a.{{ curve | join(", a.") }}]
        when curve_source is not null then [g.{{ curve | join(", g.") }}]
    end as curve,
    case when curve_source = 'grape' then t.whose_years end as whose_years,
    coalesce(a.serve_temp_min_c, g.serve_temp_min_c, c.serve_temp_min_c) as serve_temp_min_c,
    coalesce(a.serve_temp_max_c, g.serve_temp_max_c, c.serve_temp_max_c) as serve_temp_max_c,
    case
        when a.serve_temp_min_c is not null then 'appellation'
        when g.serve_temp_min_c is not null then g.told_by
        when c.serve_temp_min_c is not null then 'colour'
    end as serve_temp_basis,
    -- A known grape would tell more about it.
    w.grapes_basis <> 'stated' and not w.is_sparkling and not coalesce(a.unlike_grape, false)
    and (
        curve_source is null
        {% for axis in axes() %}
        or coalesce(a.{{ axis }}, g.{{ axis }}) is null
        {% endfor %}
    ) as lacks_grape
from {{ ref('int_wine_traits') }} as w
left join {{ ref('ontology_styles') }} as a
    on
        a.scope = 'appellation'
        and w.appellation_id = a.scope_id
        and w.colour = a.colour
        and (a.unlike_grape or {{ alike_in_bubbles("a", "w") }})
left join {{ ref('int_wine_grape_styles') }} as g on w.wine_id = g.wine_id and not coalesce(a.unlike_grape, false)
left join {{ ref('int_speaking_grapes') }} as t on w.wine_id = t.wine_id
-- The usual range of the colour, for a still wine of which no more is known.
left join {{ ref('ontology_serving') }} as c
    on w.colour = c.colour and not w.is_sparkling and not coalesce(a.unlike_grape, false)
