{#- What a text says of the taste, in three steps, each a model of its own for the stored reviews and one for the pages: its
    words, the terms among them (int_tasting_terms), and the codes a portrait counts. The rules are those of
    ontology.text_axes in Python; tests/test_warehouse.py compares the two. -#}

{#- The words of a text for the terms to be looked up in: what is said another way first put into the usual words, words that
    only stand between left out. `passed` is the list of those. -#}
{% macro taste_words(text, passed) -%}
    {%- set plain = "array_to_string(regexp_extract_all(lower(strip_accents(" ~ text ~ ")), '[a-z0-9]+'), ' ')" -%}
    list_filter(
        string_split({{ in_steps(plain, var("taste_steps")) }}, ' '),
        lambda w: not coalesce(list_contains({{ passed }}, w), false)
    )
{%- endmacro %}

{#- A text without what only looks like a taste word once accents and places are gone (portrait.not_tastes in
    ontology/tasting_taxonomy.yaml). -#}
{% macro without_other_words(text) -%}
    regexp_replace(
        lower(nfc_normalize({{ text }})), {{ quoted("\\b(" ~ var("not_tastes") | join("|") ~ ")(\\P{L}|$)") }}, ' \2', 'g'
    )
{%- endmacro %}

{#- Which terms stand in `words` (a list, with the reference_id of its text): a pair uses up its words, so "no oak" does not
    also count as "oak". A term right behind a negating word is denied: its factor is that of the word. A term counts once
    plain and once denied, however often it is written. Only a word some term starts with can match. -#}
{% macro found_terms(texts, words, vocabularies) -%}
    with each_word as (
        select
            reference_id,
            unnest({{ words }}) as word,
            unnest({{ words }}[2:]) as next_word,
            unnest(list_prepend(null, {{ words }}[:-2])) as word_before
        from {{ texts }}
    )

    select
        w.reference_id,
        t.vocabulary,
        t.term,
        coalesce(n.factor, 1) as factor
    from each_word as w
    inner join {{ ref('int_tasting_terms') }} as t
        on w.word = t.first_word and (not t.is_pair or t.term = w.word || ' ' || w.next_word)
    left join {{ ref('taxonomy_negation') }} as n on w.word_before = n.word
    where
        t.vocabulary in ('{{ vocabularies | join("', '") }}')
        and not coalesce(list_contains(t.not_before, w.next_word), false)
        and not coalesce(list_contains(t.not_after, w.word_before), false)
    group by w.reference_id, t.vocabulary, t.term, coalesce(n.factor, 1)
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
