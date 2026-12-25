-- Every wine as it is known: what was stated for it, then Vivino's taste profile, then what its style implies.
-- Wines whose appellation does not resolve are here too; dim_wines leaves them out.
with claims as (
    select
        *,
        -- The one grape that was stated, for the name: a list of several describes a blend.
        case when len(grapes) = 1 then {{ clean("grapes[1]") }} end as grape,
        string_split({{ normalise("grape") }}, ' ') as grape_words,
        string_split({{ normalise("concat_ws(' ', producer, appellation_label, classification, cuvee, '')") }}, ' ') as said_words
    from {{ ref('int_wine_claims') }}
)

select
    c.wine_id,
    coalesce(
        nullif(
            concat_ws(
                ' ',
                c.producer,
                coalesce(c.appellation_label, n.name),
                -- As in the wine's id: not when the names say it already, nor a classification of estates, which
                -- normalise leaves out.
                case
                    when not list_has_all(
                        string_split({{ normalise("concat_ws(' ', c.producer, c.cuvee, c.appellation_label, '')") }}, ' '),
                        string_split({{ normalise("c.classification") }}, ' ')
                    ) and {{ normalise("c.classification") }} <> '' then c.classification
                end,
                -- A label may print the climat with the appellation. A name in another alphabet normalises to nothing.
                case
                    when
                        {{ normalise("c.cuvee") }} <> ''
                        and contains(
                            ' ' || {{ normalise("coalesce(c.appellation_label, '')") }} || ' ', ' ' || {{ normalise("c.cuvee") }} || ' '
                        )
                        then null
                    else c.cuvee
                end,
                -- Often only the grape tells two wines of one maker, place and year apart, also when both are called
                -- "Estate Grown". Not when the name says it already ("Barbera d'Asti"), by the grape's first or last word:
                -- one in the middle is mostly a "d" or a "de".
                case
                    when c.grape_words[1] = '' or not list_has_any(c.said_words, [c.grape_words[1], c.grape_words[-1]])
                        then c.grape
                end
            ),
            ''
        ),
        c.wine_id
    ) as full_name,
    concat_ws(' ', case c.vintage_status when 'non_vintage' then 'NV' else c.vintage::varchar end, full_name) as display_name,
    c.producer,
    c.cuvee,
    c.vintage,
    c.vintage_status,
    t.colour,
    t.colour_basis,
    c.sweetness,
    t.is_sparkling,
    t.appellation_id,
    c.appellation_label,
    c.classification,
    n.name as appellation_name,
    n.hierarchy,
    coalesce(n.country, c.country_label) as country,
    coalesce(n.region, c.region_label) as region,
    t.grapes,
    t.grapes_basis,
    t.soils,
    c.oak_regime,
    c.abv,
    c.importer,
    c.barcode,
    {% for axis in axes() %}
    coalesce(
        c.{{ axis }},
        {% if axis in ["acidity", "body", "tannin"] %}v.{{ axis }},{% endif %}
        {% if axis == "oak_level" %}case when c.oak_regime in ('stainless_steel_only', 'unoaked') then 0 end,{% endif %}
        s.{{ axis }}
    )::double as {{ axis }},
    {% endfor %}
    case
        when coalesce(c.{{ axes() | join(", c.") }}) is not null then 'stated'
        when coalesce(v.acidity, v.body, v.tannin) is not null then 'vivino'
        when s.structure_basis is not null then s.structure_basis
        -- Only the oak level, from a stated regime.
        when c.oak_regime in ('stainless_steel_only', 'unoaked') then 'stated'
        else 'unknown'
    end as structure_basis,
    -- A stated end of the range moves the other one only when they would cross.
    coalesce(c.serve_temp_min_c, least(s.serve_temp_min_c, c.serve_temp_max_c)) as serve_temp_min_c,
    coalesce(c.serve_temp_max_c, greatest(s.serve_temp_max_c, c.serve_temp_min_c)) as serve_temp_max_c,
    coalesce(c.decant_minutes, s.decant_minutes) as decant_minutes,
    s.glass,
    s.text_sha as style_text_sha
from claims as c
inner join {{ ref('int_wine_traits') }} as t on t.wine_id = c.wine_id
inner join {{ ref('int_wine_styles') }} as s on s.wine_id = c.wine_id
left join {{ ref('dim_appellations') }} as n on n.appellation_id = t.appellation_id
left join {{ ref('int_vivino_matches') }} as v on v.wine_id = c.wine_id
