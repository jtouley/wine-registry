-- Every wine as it is known: what was stated for it, then Vivino's taste profile, then what its style implies.
-- A wine whose appellation does not resolve is here too, without a place.
{% set no_oak = "c.oak_regime in ('stainless_steel_only', 'unoaked')" %}

with label_words as (
    select
        list(word) filter (role = 'grape_filler') as fillers,
        list(word) filter (role = 'unoaked') as unoaked
    from {{ staged('ontology_label_words') }}
),

claims as (
    select
        c.* replace (
            coalesce(
                c.oak_regime,
                case
                    when list_bool_or(list_transform(l.unoaked, lambda w: contains(' ' || {{ normalise("c.cuvee") }} || ' ', ' ' || w || ' ')))
                        then 'unoaked'
                end
            ) as oak_regime
        ),
        -- Of a page's only one that the ontology knows: a page can write anything there, and a name is no place for it.
        case when not (c.has_grapes_of_a_page and g.unknown_names <> []) then g.only_name end as grape,
        g.shares,
        concat_ws(' ', c.producer, c.appellation_label, c.classification, c.cuvee, '') as said,
        string_split({{ normalise("grape") }}, ' ') as grape_words,
        -- What tells the grape in a name: its first and its last word ("Barbera d'Asti", "Verduno Pelaverga"), but no
        -- colour or other word that many grapes share. One in the middle is mostly a "d" or a "de".
        list_filter([grape_words[1], grape_words[-1]], lambda w: w <> '' and not list_contains(l.fillers, w)) as telling_words,
        -- The whole name is compared in any alphabet; normalise leaves only the Latin one.
        list_has_any(string_split({{ normalise("said") }}, ' '), telling_words)
        or contains({{ name_key("said") }}, {{ name_key("grape") }}) as says_the_grape
    from {{ ref('int_wine_facts') }} as c
    cross join label_words as l
    left join {{ ref('int_wine_grapes') }} as g on g.wine_id = c.wine_id
)

select
    c.wine_id,
    concat_ws(
        ' ',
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
                    end
                ),
                ''
            ),
            c.wine_id
        ),
        -- Often only the grape tells two wines of one maker, place and year apart, also when both are called
        -- "Estate Grown".
        case when not c.says_the_grape then c.grape end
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
    -- Where only a region is on record, the country is that of the region.
    coalesce(n.country, c.country_label, r.country) as country,
    coalesce(n.region, c.region_label) as region,
    c.region_label,
    t.grapes,
    c.shares as grape_shares,
    t.usual_grapes,
    t.grapes_basis,
    t.unknown_grapes,
    s.lacks_grape,
    t.soils,
    c.oak_regime,
    c.abv,
    c.importer,
    c.barcode,
    list_filter(
        coalesce(c.facts_from_the_web, []), lambda fact: t.colour_basis = 'page' or not starts_with(fact, 'colour: ')
    ) as facts_from_the_web,
    {% for axis in axes() %}
    coalesce(
        c.{{ axis }},
        {% if axis in ["acidity", "body", "tannin"] %}v.{{ axis }},{% endif %}
        {% if axis == "oak_level" %}case when {{ no_oak }} then 0 end,{% endif %}
        s.{{ axis }}
    )::double as {{ axis }},
    {% endfor %}
    case
        when coalesce(c.{{ axes() | join(", c.") }}) is not null then 'stated'
        when coalesce(v.acidity, v.body, v.tannin) is not null then 'vivino'
        when s.structure_basis is not null then s.structure_basis
        -- Only the oak level, from a stated regime.
        when {{ no_oak }} then 'stated'
        else 'unknown'
    end as structure_basis,
    list_filter([
        {% for axis in axes() %}
        case when c.{{ axis }} is not null{{ " or " ~ no_oak if axis == "oak_level" }} then '{{ axis }}' end{{ "," if not loop.last }}
        {% endfor %}
    ], lambda axis: axis is not null) as stated_axes,
    -- A stated end of the range moves the other one only when they would cross.
    coalesce(c.serve_temp_min_c, least(s.serve_temp_min_c, c.serve_temp_max_c)) as serve_temp_min_c,
    coalesce(c.serve_temp_max_c, greatest(s.serve_temp_max_c, c.serve_temp_min_c)) as serve_temp_max_c,
    case when coalesce(c.serve_temp_min_c, c.serve_temp_max_c) is not null then 'stated' else s.serve_temp_basis end
        as serve_temp_basis,
    coalesce(c.decant_minutes, s.decant_minutes) as decant_minutes,
    c.decant_minutes is not null as decant_is_stated,
    s.glass,
    s.text_sha as style_text_sha
from claims as c
inner join {{ ref('int_wine_traits') }} as t on t.wine_id = c.wine_id
inner join {{ ref('int_wine_styles') }} as s on s.wine_id = c.wine_id
left join {{ ref('dim_appellations') }} as n on n.appellation_id = t.appellation_id
left join {{ staged('ontology_names') }} as m on m.name_norm = {{ normalise("c.region_label") }}
left join {{ ref('dim_appellations') }} as r on r.appellation_id = m.appellation_id
left join {{ ref('int_vivino_matches') }} as v on v.wine_id = c.wine_id
