-- What the style of each wine implies: that of its appellation in its colour, else that of its grape, field by field.
-- The grape is the first stated one with a style in that colour. When none is known, the label may name a kind of blend,
-- such as a Meritage. When nobody stated any either, the place may tell how the wine ages (_implied in ontology.py); it
-- never stands in for a stated grape the ontology does not know. And a rosé or an orange wine has at least the one style
-- of its colour, whatever it is of. Each is marked as what it is, never as a grape. grape_note says when a stated grape
-- speaks for a wine of which it is not the main part.
-- It says nothing about a wine from a place that makes another kind of wine than its grapes suggest (unlike_grape: sweet,
-- fortified or aged under flor). The style of a still wine says nothing about a sparkling one, nor the other way round.
{% set curve = ["drink_from_years", "peak_start_years", "peak_end_years", "drink_by_years"] %}
with wines as (
    select * from {{ ref('int_wine_traits') }}
),

grapes as (
    select w.wine_id, g.grape_id, g.place, 'grape' as told_by
    from wines as w, unnest(w.grapes) with ordinality as g (grape_id, place)
    where w.grapes_basis = 'stated'
    union all
    select wine_id, label_blend, 1, 'label'
    from wines
    where label_blend is not null
    union all
    select w.wine_id, m.grape_id, null, 'colour'
    from wines as w
    inner join {{ staged('ontology_made_as') }} as m on m.colour = w.colour
    union all
    select w.wine_id, i.grape_id, 1, 'appellation'
    from wines as w
    inner join {{ staged('ontology_implied_grapes') }} as i on i.appellation_id = w.appellation_id and i.colour = w.colour
    where w.grapes_basis <> 'stated' and w.unknown_grapes = [] and w.label_blend is null
),

grape_styles as (
    select w.wine_id, g.told_by, s.*
    from wines as w
    inner join grapes as g on g.wine_id = w.wine_id
    inner join {{ staged('ontology_styles') }} as s
        on s.scope = 'grape' and s.scope_id = g.grape_id and s.colour = w.colour
        and coalesce(s.is_sparkling = w.told_sparkling, true)
    qualify row_number() over (partition by w.wine_id order by g.place nulls last) = 1
),

-- Of a stated grape that speaks for a wine of which it is not the main part: which one, and what is known of the rest.
partial as (
    select
        g.wine_id,
        list_position(m.grape_ids, g.scope_id) as nth,
        m.shares[nth] as share,
        'The years are those of ' || m.names[nth] || coalesce(', ' || format('{:g}', share) || ' % of the wine', '')
        || coalesce(', because its main grape, "' || m.unknown_main || '", is not known', '') || '.' as note
    from grape_styles as g
    inner join {{ ref('int_wine_grapes') }} as m on m.wine_id = g.wine_id
    where g.told_by = 'grape' and (m.unknown_main is not null or share < {{ var("main_grape_from") }})
)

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
    case when curve_source = 'grape' then p.note end as grape_note,
    coalesce(a.serve_temp_min_c, g.serve_temp_min_c, c.serve_temp_min_c) as serve_temp_min_c,
    coalesce(a.serve_temp_max_c, g.serve_temp_max_c, c.serve_temp_max_c) as serve_temp_max_c,
    case
        when a.serve_temp_min_c is not null then 'appellation'
        when g.serve_temp_min_c is not null then g.told_by
        when c.serve_temp_min_c is not null then 'colour'
    end as serve_temp_basis,
    -- A known grape would tell more about it.
    w.grapes_basis <> 'stated' and not w.is_sparkling and a.unlike_grape is not true
        and (
            curve_source is null
            {% for axis in axes() %}
            or coalesce(a.{{ axis }}, g.{{ axis }}) is null
            {% endfor %}
        ) as lacks_grape
from wines as w
left join {{ staged('ontology_styles') }} as a
    on a.scope = 'appellation' and a.scope_id = w.appellation_id and a.colour = w.colour
    and (a.unlike_grape or coalesce(a.is_sparkling = w.told_sparkling, true))
left join grape_styles as g on g.wine_id = w.wine_id and a.unlike_grape is not true
left join partial as p on p.wine_id = w.wine_id
-- The usual range of the colour, for a still wine of which no more is known.
left join {{ staged('ontology_serving') }} as c on c.colour = w.colour and not w.is_sparkling and a.unlike_grape is not true
