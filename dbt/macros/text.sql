{#- A name in the form names are matched in. The steps are those of ontology.normalise in Python, from the same file
    (ontology/name_normalisation.yaml); tests/test_warehouse.py compares the two on every ontology name. -#}
{% macro normalise(text) -%}
    {%- set ns = namespace(sql="strip_accents(lower(" ~ text ~ "))") -%}
    {%- for pattern, replacement in var("name_steps") -%}
        {%- set ns.sql = "regexp_replace(" ~ ns.sql ~ ", " ~ quoted(pattern) ~ ", " ~ quoted(replacement) ~ ", 'g')" -%}
    {%- endfor -%}
    trim(regexp_replace({{ ns.sql }}, '\s+', ' ', 'g'))
{%- endmacro %}

{#- The words of a name, normalised, those of one letter left out. With an apostrophe in it, both ways: "D'Or" gives "or"
    and "dor", because people leave the mark out. -#}
{% macro words_of(text) -%}
    list_distinct(list_filter(
        string_split({{ normalise("concat_ws(' ', " ~ text ~ ", regexp_replace(" ~ text ~ ", '[''’`]', '', 'g'))") }}, ' '),
        lambda w: length(w) > 1
    ))
{%- endmacro %}

{% macro quoted(text) -%}
    '{{ text | replace("'", "''") }}'
{%- endmacro %}

{#- A time of the lake, which is UTC, on the clock of this computer: the one "today" is read from (settings.today). -#}
{% macro local(moment) -%}
    ({{ moment }} at time zone 'UTC' at time zone {{ quoted(var("time_zone")) }})
{%- endmacro %}

{#- The same, for a sentence. -#}
{% macro minute(moment) -%}
    strftime({{ local(moment) }}, '%Y-%m-%d %H:%M')
{%- endmacro %}

{#- Text from a photo, a page or a person, without control and invisible characters; null when nothing is left. -#}
{% macro clean(text) -%}
    nullif(trim(regexp_replace({{ text }}, '\p{C}+', ' ', 'g')), '')
{%- endmacro %}

{#- A text as lower-case words with one space around each. Accents stay: rosé is a wine, rose a flower. -#}
{% macro spaced_words(text) -%}
    concat(' ', trim(regexp_replace(nfc_normalize(lower({{ text }})), '[^\p{L}\p{N}]+', ' ', 'g')), ' ')
{%- endmacro %}

{#- The colour a title plainly states, by the lists of ontology/colour_words.yaml, the first that matches; else null.
    Takes both as spaced_words, the title without the maker's name. -#}
{% macro colour_in_title(title, variety) -%}
    case
        {% for colour, phrases in var("title_colours").items() %}
        when {% for phrase in phrases -%}
            contains({{ title }}, replace({{ quoted(" " ~ phrase ~ " ") }}, '{grape}', trim({{ variety }})))
            {%- if not loop.last %} or {% endif %}
        {%- endfor %}
        then {{ quoted(colour) }}
        {% endfor %}
    end
{%- endmacro %}
