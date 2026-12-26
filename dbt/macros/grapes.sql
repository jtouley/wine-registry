{#- The share of a grape that was named more than once: all of them together, or none when one of them has none. -#}
{% macro whole_share(share) -%}
    case when count({{ share }}) = count(*) then sum({{ share }}) end
{%- endmacro %}

{#- The colour that the grapes of a wine have. An orange wine is made of white ones, where the white one is, and pages call it white. -#}
{% macro made_of(colour) -%}
    case when {{ colour }} = 'orange' then 'white' else {{ colour }} end
{%- endmacro %}

{#- Whether a place makes wine of a colour: any, when nobody wrote down which it makes. -#}
{% macro makes_colour(place_colours, colour) -%}
    ({{ place_colours }} = [] or list_contains({{ place_colours }}, {{ colour }}))
{%- endmacro %}

{#- The style of a still wine says nothing about a sparkling one, nor the other way round. Where either is not known, it may. -#}
{% macro alike_in_bubbles(style, wine) -%}
    coalesce({{ style }}.is_sparkling = {{ wine }}.told_sparkling, true)
{%- endmacro %}
