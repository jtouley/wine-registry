{#- A name in the form names are matched in. The steps are those of ontology.normalise in Python, from the same file
    (ontology/name_normalisation.yaml); tests/test_warehouse.py compares the two on every ontology name. -#}
{% macro normalise(text) -%}
    {#- The first seven, on letters and signs, change something in most names; the others, on words, in few. Where the line
        is drawn only decides how fast it is. -#}
    {%- set steps, on_signs = var("name_steps"), 7 -%}
    {%- set plain = in_steps("strip_accents(lower(" ~ text ~ "))", steps[:on_signs]) -%}
    trim(regexp_replace({{ in_rare_steps(plain, steps[on_signs:]) }}, '\s+', ' ', 'g'))
{%- endmacro %}

{#- A text after one replacement after another. -#}
{% macro in_steps(text, steps) -%}
    {%- set ns = namespace(sql=text) -%}
    {%- for pattern, replacement in steps -%}
        {%- set ns.sql = "regexp_replace(" ~ ns.sql ~ ", " ~ quoted(pattern) ~ ", " ~ quoted(replacement) ~ ", 'g')" -%}
    {%- endfor -%}
    {{ ns.sql }}
{%- endmacro %}

{#- The same, for steps that change few texts. One look for all of their patterns at once comes first: where it finds none, no
    step would change anything. -#}
{% macro in_rare_steps(text, steps) -%}
    {%- set any_of_them = "(?:" ~ steps | map('first') | join(")|(?:") ~ ")" -%}
    list_transform([{{ text }}], lambda whole: case
        when regexp_matches(whole, {{ quoted(any_of_them) }}) then {{ in_steps("whole", steps) }} else whole
    end)[1]
{%- endmacro %}

{#- The words of a name, normalised. With an apostrophe in it, both ways: "D'Or" gives "or" and "dor", because people leave
    the mark out. A letter that only the mark sets apart, that "d", is no word; any other is one, and so is a number: "Bin 7"
    is not "Bin 9". -#}
{% macro words_of(text) -%}
    {%- set apart = "regexp_replace(" ~ text ~ ", '(^|[^\\p{L}\\p{N}])\\p{L}[''’`´]|[''’`´]\\p{L}([^\\p{L}\\p{N}]|$)', ' ', 'g')" -%}
    {%- set joined = "regexp_replace(" ~ text ~ ", '[''’`´]', '', 'g')" -%}
    list_distinct({{ house("concat_ws(' ', " ~ apart ~ ", " ~ joined ~ ")") }})
{%- endmacro %}

{#- Every run of the words of a normalised name, "pinot", "noir" and "pinot noir": to look all names of a long list up in it
    at once. Looking for each of them in the name takes ten times as long. -#}
{% macro runs_of(name) -%}
    {%- set words = "string_split(trim(" ~ name ~ "), ' ')" -%}
    flatten(list_transform(range(1, len({{ words }}) + 1), lambda f: list_transform(
        range(f, len({{ words }}) + 1), lambda t: array_to_string({{ words }}[f:t], ' ')
    )))
{%- endmacro %}

{#- The words of a list of config/ or ontology/, to look a word up in. -#}
{% macro listed(words) -%}
    {% for word in words %}{{ quoted(word) }}{{ ", " if not loop.last }}{% endfor %}
{%- endmacro %}

{#- The words that many producers have: "Domaine", "Weingut" (matching.generic_words in config/recommendations.yaml). -#}
{% macro generic_words() -%}
    {{ listed(var("recommendations")["matching"]["generic_words"]) }}
{%- endmacro %}

{#- The words that tell one producer from another. -#}
{% macro maker_words(name) -%}
    coalesce(list_filter(
        string_split({{ normalise(name) }}, ' '), lambda w: w <> '' and w not in ({{ generic_words() }})
    ), [])
{%- endmacro %}

{#- The same as one text, whatever their order: "Quillo & Marn" and "Marn Quillo" are one. -#}
{% macro maker_in_order(name) -%}
    array_to_string(list_sort({{ maker_words(name) }}), ' ')
{%- endmacro %}

{#- The words of a wine's name that tell it from another, or all of them when it is made of nothing but the others. -#}
{% macro telling_words(words) -%}
    coalesce(
        nullif(list_filter({{ words }}, lambda w: w not in ({{ listed(var("same_wine_without")) }})), []), {{ words }}
    )
{%- endmacro %}

{#- The letters that normalise leaves out because they are not Latin. -#}
{% macro other_letters(text) -%}
    regexp_replace(lower({{ text }}), '[\p{Latin}\P{L}ªº]+', '', 'g')
{%- endmacro %}

{% macro quoted(text) -%}
    '{{ text | replace("'", "''") }}'
{%- endmacro %}

{#- The names of a list in a sentence: "one", "another". -#}
{% macro names_of(names) -%}
    ('"' || array_to_string({{ names }}, '", "') || '"')
{%- endmacro %}

{#- A time of the lake, which is UTC, on the clock of this computer: the one "today" is read from (settings.today). -#}
{% macro local(moment) -%}
    ({{ moment }} at time zone 'UTC' at time zone {{ quoted(var("time_zone")) }})
{%- endmacro %}

{#- The time in UTC at which a day begins on that clock. -#}
{% macro day_begins(day) -%}
    (cast({{ day }} as timestamp) at time zone {{ quoted(var("time_zone")) }} at time zone 'UTC')
{%- endmacro %}

{#- A time of the lake for a sentence. -#}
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
    the end of a word. wines.key in Python does the same. -#}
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

{#- A pattern for any of these phrases, in a text whose words are two spaces apart. -#}
{% macro any_of(phrases) -%}
    concat(' (?:', replace(array_to_string({{ phrases }}, '|'), ' ', '  '), ') ')
{%- endmacro %}

{#- The same, for one that comes within six words of ^, and before a |. -#}
{% macro soon_after_this_wine(phrases) -%}
    concat(' \^  (?:[\p{L}\p{N},]+  ){0,6}?', ltrim({{ any_of(phrases) }}))
{%- endmacro %}
