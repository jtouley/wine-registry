-- What the style of each wine implies: that of its appellation in its colour, else that of its main grape, field by
-- field. The main grape is the first one with a style in that colour. It says nothing about a wine from a place that
-- makes another kind of wine than its grapes suggest (unlike_grape: sweet, fortified or aged under flor).
-- The style of a still wine says nothing about a sparkling one, nor the other way round.
{% set curve = ["drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years"] %}
with grape_styles as (
    select w.wine_id, s.*
    from {{ ref('int_wine_traits') }} as w, unnest(w.grapes) with ordinality as g (grape_id, place)
    inner join {{ staged('ontology_styles') }} as s
        on s.scope = 'grape' and s.scope_id = g.grape_id and s.colour = w.colour
        and coalesce(s.is_sparkling = w.told_sparkling, true)
    qualify row_number() over (partition by w.wine_id order by g.place) = 1
)

select
    w.wine_id,
    {% for field in axes() + ["serve_temp_min_c", "serve_temp_max_c", "decant_minutes", "glass", "text_sha"] %}
    coalesce(a.{{ field }}, g.{{ field }}) as {{ field }},
    {% endfor %}
    case
        when coalesce(a.{{ axes() | join(", a.") }}) is not null then 'appellation'
        when coalesce(g.{{ axes() | join(", g.") }}) is not null then 'grape'
    end as structure_basis,
    -- Years after the vintage: ready, peak starts, peak ends, drink by. A curve is taken whole or not at all.
    case
        when a.{{ curve | join(" + a.") }} is not null then 'appellation'
        when g.{{ curve | join(" + g.") }} is not null then 'grape'
    end as curve_source,
    case curve_source
        when 'appellation' then [a.{{ curve | join(", a.") }}]
        when 'grape' then [g.{{ curve | join(", g.") }}]
    end as curve
from {{ ref('int_wine_traits') }} as w
left join {{ staged('ontology_styles') }} as a
    on a.scope = 'appellation' and a.scope_id = w.appellation_id and a.colour = w.colour
    and (a.unlike_grape or coalesce(a.is_sparkling = w.told_sparkling, true))
left join grape_styles as g on g.wine_id = w.wine_id and a.unlike_grape is not true
