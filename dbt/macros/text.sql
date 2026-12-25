{#- A name in the form names are matched in. The steps are those of ontology.normalise in Python, from the same file
    (ontology/name_normalisation.yaml); tests/test_warehouse.py compares the two on every ontology name. -#}
{% macro normalise(text) -%}
    {%- set ns = namespace(sql="strip_accents(lower(" ~ text ~ "))") -%}
    {%- for pattern, replacement in var("name_steps") -%}
        {%- set ns.sql = "regexp_replace(" ~ ns.sql ~ ", " ~ quoted(pattern) ~ ", " ~ quoted(replacement) ~ ", 'g')" -%}
    {%- endfor -%}
    trim(regexp_replace({{ ns.sql }}, '\s+', ' ', 'g'))
{%- endmacro %}

{% macro quoted(text) -%}
    '{{ text | replace("'", "''") }}'
{%- endmacro %}

{#- The names of a list in a sentence: "one", "another". -#}
{% macro names_of(list) -%}
    ('"' || array_to_string({{ list }}, '", "') || '"')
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

{#- A text as lower-case words with one space around each. Accents stay: rosé is a wine, rose a flower.
    The range is the block of Chinese letters that Unicode 15.1 added: Python knows them as letters, DuckDB not yet. -#}
{% macro spaced_words(text) -%}
    concat(' ', trim(regexp_replace(nfc_normalize(lower({{ text }})), '[^\p{L}\p{N}\x{2EBF0}-\x{2EE5D}]+', ' ', 'g')), ' ')
{%- endmacro %}

{#- What two names are compared by: letters and digits, without case, accents and signs. A Greek sigma is one letter, also at
    the end of a word. units.key in Python does the same. -#}
{% macro name_key(text) -%}
    {{ spaced_words("replace(strip_accents(" ~ text ~ "), 'ς', 'σ')") }}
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

{#- Text of an outside source, without control characters and runs of spaces; null when nothing is left. -#}
{% macro tidy(text) -%}
    nullif(trim(regexp_replace({{ text }}, '[\x00-\x20\x7f-\x{a0}]+', ' ', 'g')), '')
{%- endmacro %}

{#- What a row is known by when its source gives it no number: a hash of the columns that make it distinct. -#}
{% macro hash_of(columns) -%}
    md5(to_json([{% for c in columns %}cast({{ c }} as varchar){{ ", " if not loop.last }}{% endfor %}]))
{%- endmacro %}
