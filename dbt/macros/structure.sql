{#- Each of the seven axes less the middle of its 0 to 5 scale, so that the cosine compares shape; null unless all are known. -#}
{% macro structure_vector(acidity, minerality, body, tannin, oak_level, fruit_ripeness, aromatic_spice) -%}
    {%- set axes = [acidity, minerality, body, tannin, oak_level, fruit_ripeness, aromatic_spice] -%}
    case when {{ axes | join(" is not null and ") }} is not null
        then cast([{% for axis in axes %}{{ axis }} - 2.5{{ ", " if not loop.last }}{% endfor %}] as float[7])
    end
{%- endmacro %}

{#- A baseline axis moved by the words of a text, kept on the 0 to 5 scale. -#}
{% macro shifted(baseline, effect) -%}
    case
        when {{ baseline }} is not null
            then cast(round(cast(greatest(0, least(5, {{ baseline }} + coalesce({{ effect }}, 0))) as decimal(38, 8)), 3) as double)
    end
{%- endmacro %}
