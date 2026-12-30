{#- What a text says of the taste, in three steps, each a model of its own for the stored reviews and one for the pages: its
    words, the terms among them (int_tasting_terms), and the codes a portrait counts. The rules are those of
    ontology.text_axes in Python; tests/test_warehouse.py compares the two. -#}

{#- The words of a text for the terms to be looked up in: what is said another way first put into the usual words, words that
    only stand between left out. `passed` is the list of those. -#}
{% macro taste_words(text, passed) -%}
    {%- set plain = "array_to_string(regexp_extract_all(lower(strip_accents(" ~ text ~ ")), '[a-z0-9]+'), ' ')" -%}
    list_filter(
        string_split({{ in_rare_steps(plain, var("taste_steps")) }}, ' '),
        lambda w: not coalesce(list_contains({{ passed }}, w), false)
    )
{%- endmacro %}

{#- A text without what only looks like a taste word once accents and places are gone (portrait.not_tastes in
    ontology/tasting_taxonomy.yaml). -#}
{% macro without_other_words(text) -%}
    regexp_replace(lower(nfc_normalize({{ text }})), {{ other_words() }}, ' \2', 'g')
{%- endmacro %}

{#- Whether there is any of that in it. -#}
{% macro has_other_words(text) -%}
    regexp_matches(lower(nfc_normalize({{ text }})), {{ other_words() }})
{%- endmacro %}

{% macro other_words() -%}
    {{ quoted("\\b(" ~ var("not_tastes") | join("|") ~ ")(\\P{L}|$)") }}
{%- endmacro %}

{#- Whether a term that begins with `word` stands there, with the words around it. A pair uses up its words, so "no oak" does
    not also count as "oak" (int_tasting_terms). -#}
{% macro is_said_there(term, not_before, not_after, word_before, word, next_word) -%}
    (
        ({{ term }} = {{ word }} or {{ term }} = {{ word }} || ' ' || {{ next_word }})
        and not coalesce(list_contains({{ not_before }}, {{ next_word }}), false)
        and not coalesce(list_contains({{ not_after }}, {{ word_before }}), false)
    )
{%- endmacro %}

{#- Whether a term counts for a portrait: a word that is denied does not. -#}
{% macro is_meant(vocabulary, factor) -%}
    ({{ vocabulary }} <> 'word' or {{ factor }} = 1)
{%- endmacro %}

{#- The words of a page that only name the acidity say nothing of how much there is, unless they deny it. -#}
{% macro only_names_it(term) -%}
    {{ term }} in ({{ listed(var("page_mentions")) }})
{%- endmacro %}

{#- The code of what the terms of a text come to: "acidity+" or "acidity-" by the sum of those of that axis, and "taste:citrus",
    "sweet:off dry" or "made:lees" for a word of `portrait` in ontology/tasting_taxonomy.yaml. -#}
{% macro said_as(vocabulary, axis, code, moved) -%}
    case
        when {{ vocabulary }} = 'word' then {{ code }}
        when {{ moved }} > 0 then {{ axis }} || '+'
        when {{ moved }} < 0 then {{ axis }} || '-'
    end
{%- endmacro %}
