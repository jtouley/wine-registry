{#- How the names of a wine and of its maker are read, for a portrait: the int_portrait_* models put what stored reviews say
    together by them. -#}

{#- The words of a producer's name as spelled, in their order. -#}
{% macro house(name) -%}
    list_filter(string_split({{ normalise(name) }}, ' '), lambda w: w <> '')
{%- endmacro %}

{#- Its own words, and those many producers have: "Domaine X" and "Maison X" are two houses, "Michel Jean" is not "Jean
    Michel". -#}
{% macro house_name(words) -%}
    array_to_string(list_filter({{ words }}, lambda w: w not in ({{ generic_words() }})), ' ')
{%- endmacro %}

{% macro house_kind(words) -%}
    list_sort(list_distinct(list_filter({{ words }}, lambda w: w in ({{ generic_words() }}))))
{%- endmacro %}

{#- What of the words of a wine says which cru it is. -#}
{% macro cru_of(words) -%}
    list_filter({{ words }}, lambda w: w in ('premier', 'grand', 'cru'))
{%- endmacro %}

{#- What a wine is called, with its place: without the maker's words, the grape's and those that tell no two wines apart.
    One wine of two sources has the same. -#}
{% macro designation(words, others) -%}
    list_sort(list_distinct(list_transform(list_filter({{ words }}, lambda w: not list_contains({{ others }}, w)
        and w not in ({{ listed(var("same_wine_without")) }}, {{ listed(var("portrait")["same_house"]) }})),
        lambda w: case when w = '1er' then 'premier' else w end)))
{%- endmacro %}

{#- The words of a maker that other makers don't share, else all it has. One maker of two sources has the same key. -#}
{% macro own_words(producer_words) -%}
    coalesce(
        nullif(list_filter({{ producer_words }}, lambda w: w not in ({{ generic_words() }})), []), {{ producer_words }}
    )
{%- endmacro %}

{% macro maker_key(producer_words, producer) -%}
    array_to_string(list_sort({{ own_words(producer_words) }}), ' ') || {{ other_letters(producer) }}
{%- endmacro %}
