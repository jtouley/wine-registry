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
    regexp_replace(lower(nfc_normalize({{ text }})), '\b({{ var("not_tastes") | join("|") }})(\P{L}|$)', ' \2', 'g')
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

{#- What each text says, as codes of a portrait: "acidity+" or "acidity-" by the sum of its terms of that axis, and
    "taste:citrus", "sweet:off dry" or "made:lees" for the words of `portrait` in ontology/tasting_taxonomy.yaml, a denied one
    left out. One row per text and code. A term of `unsaid` counts only when it is denied: the words of a page that only name
    the acidity say nothing of how much there is. -#}
{% macro review_codes(found, unsaid=[]) -%}
    select
        f.reference_id,
        case
            when f.vocabulary = 'word' then t.code
            else t.axis || case when sum(t.effect * f.factor) > 0 then '+' else '-' end
        end as code
    from {{ found }} as f
    inner join {{ ref('int_tasting_terms') }} as t on f.vocabulary = t.vocabulary and f.term = t.term
    where
        case
            when f.vocabulary = 'word' then f.factor = 1
            {%- if unsaid %}
            when f.term in ('{{ unsaid | join("', '") }}') then f.factor <> 1
            {%- endif %}
            else true
        end
    group by f.reference_id, f.vocabulary, t.axis, t.code
    having f.vocabulary = 'word' or sum(t.effect * f.factor) <> 0
{%- endmacro %}
