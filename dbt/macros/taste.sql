{#- Taste is kept apart for red, white and all other wine: rosé, orange and sparkling. Null without a colour. -#}
{% macro wine_kind(colour, is_sparkling) -%}
    case
        when {{ colour }} is null then null
        when {{ is_sparkling }} or {{ colour }} not in ('red', 'white') then 'other'
        else {{ colour }}
    end
{%- endmacro %}

{#- A style that is a colour, or sparkling, and not a sweetness. -#}
{% macro is_colour(style) -%}
    {{ style }} in ('red', 'white', 'rose', 'orange', 'sparkling')
{%- endmacro %}

{#- The axes of a row as distances from the average wine of its kind, in standard deviations (int_taste_typical); null
    unless all are known. -#}
{% macro distance(wine, typical) -%}
    case when {{ wine }}.{{ axes() | join(" is not null and " ~ wine ~ ".") }} is not null and {{ typical }}.average is not null
        then [
            {%- for axis in axes() -%}
            ({{ wine }}.{{ axis }} - {{ typical }}.average[{{ loop.index }}]) / {{ typical }}.spread[{{ loop.index }}]{{ ", " if not loop.last }}
            {%- endfor -%}
        ]::float[7]
    end
{%- endmacro %}
