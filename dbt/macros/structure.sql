{#- The seven structure axes, in the order of every structure_vector. -#}
{% macro axes() -%}
    {{ return(["acidity", "minerality", "body", "tannin", "oak_level", "fruit_ripeness", "aromatic_spice"]) }}
{%- endmacro %}

{#- Each axis less the middle of its 0 to 5 scale, so that the cosine compares shape; null unless all are known. -#}
{% macro structure_vector() -%}
    case when {{ axes() | join(" is not null and ") }} is not null
        then [{% for axis in axes() %}{{ axis }} - 2.5{{ ", " if not loop.last }}{% endfor %}]::float[7]
    end
{%- endmacro %}

{#- Cosine of two vectors; null when either is missing or all zeros, which has no direction. -#}
{% macro cosine(a, b) -%}
    case when isfinite(array_cosine_similarity({{ a }}, {{ b }})) then array_cosine_similarity({{ a }}, {{ b }})::double end
{%- endmacro %}

{#- The score of a wine against the palate; recs/similar.py uses the same formula: the mean of the two cosines
    weighted by weights.structure and weights.notes. For a wine without a text, `notes` is the average note cosine of
    the candidates: structure cosines run higher than note cosines, so structure alone would put every wine without a
    review on top. Structure alone is the score only when no candidate has a note cosine. -#}
{% macro similarity_score(structure, notes) -%}
    {%- set weights = var("recommendations")["weights"] -%}
    case when {{ notes }} is null then {{ structure }}
        else ({{ weights["structure"] }} * {{ structure }} + {{ weights["notes"] }} * {{ notes }})
            / ({{ weights["structure"] }} + {{ weights["notes"] }})
    end
{%- endmacro %}

{#- A baseline axis moved by the words of a text, kept on the 0 to 5 scale. -#}
{% macro shifted(baseline, effect) -%}
    case when {{ baseline }} is not null then round(greatest(0, least(5, {{ baseline }} + coalesce({{ effect }}, 0))), 3) end
{%- endmacro %}
