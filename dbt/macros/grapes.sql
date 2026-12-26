{#- The share of a grape that was named more than once: all of them together, or none when one of them has none. -#}
{% macro whole_share(share) -%}
    case when count({{ share }}) = count(*) then sum({{ share }}) end
{%- endmacro %}

{#- The colour that the grapes of a wine have. An orange wine is made of white ones, where the white one is, and pages call it white. -#}
{% macro made_of(colour) -%}
    case when {{ colour }} = 'orange' then 'white' else {{ colour }} end
{%- endmacro %}
