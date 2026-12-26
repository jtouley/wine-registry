-- Every wine as it is known: what was stated for it, then Vivino's taste profile, then what its style implies.
-- Wines whose appellation does not resolve are here too; dim_wines leaves them out.
{% set no_oak = "c.oak_regime in ('stainless_steel_only', 'unoaked')" %}

select
    c.wine_id,
    called.full_name,
    called.display_name,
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
    g.shares as grape_shares,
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
    cast(coalesce(
        c.{{ axis }},
        {% if axis in ["acidity", "body", "tannin"] %}v.{{ axis }},{% endif %}
        {% if axis == "oak_level" %}case when {{ no_oak }} then 0 end,{% endif %}
        s.{{ axis }}
    ) as double) as {{ axis }},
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
        case
            when c.{{ axis }} is not null{{ " or " ~ no_oak if axis == "oak_level" }} then '{{ axis }}'
        end{{ "," if not loop.last }}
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
from {{ ref('int_wine_facts') }} as c
inner join {{ ref('int_wine_names') }} as called on c.wine_id = called.wine_id
inner join {{ ref('int_wine_traits') }} as t on c.wine_id = t.wine_id
inner join {{ ref('int_wine_styles') }} as s on c.wine_id = s.wine_id
left join {{ ref('int_wine_grapes') }} as g on c.wine_id = g.wine_id
left join {{ ref('ontology_appellations') }} as n on t.appellation_id = n.appellation_id
left join {{ ref('ontology_names') }} as m on m.name_norm = {{ normalise("c.region_label") }}
left join {{ ref('ontology_appellations') }} as r on m.appellation_id = r.appellation_id
left join {{ ref('int_vivino_matches') }} as v on c.wine_id = v.wine_id
