{#- The models name the staged files they read, so that each is seen where it is read. `negation` is taxonomy_negation.
    The words of each text of `texts` (reference_id, note_text), for the models that look words up in it: what is said another
    way first put into the usual words, words that only stand between left out. The rules are those of ontology.text_axes. -#}
{% macro review_words(texts, negation) -%}
    select
        t.reference_id,
        list_filter(
            string_split({{ in_steps("t.text", var("taste_steps")) }}, ' '), lambda w: not list_contains(p.passed, w)
        ) as words
    from (
        select reference_id, array_to_string(regexp_extract_all(lower(strip_accents(note_text)), '[a-z0-9]+'), ' ') as text
        from {{ texts }}
        where note_text is not null
    ) as t
    cross join (
        select coalesce(list(word), []) as passed from {{ negation }} where factor is null
    ) as p
{%- endmacro %}

{#- The texts without what only looks like a taste word once accents and places are gone (`phrases`, plain words). -#}
{% macro without(texts, phrases) -%}
    select
        reference_id,
        regexp_replace(
            lower(nfc_normalize(note_text)), '\b({{ phrases | join("|") }})(\P{L}|$)', ' \2', 'g'
        ) as note_text
    from {{ texts }}
{%- endmacro %}

{#- Where each term of `terms` (term, first_word, is_pair) stands in those words: a pair uses up its words, and a term
    counts once plain and once denied, however often it is written. -#}
{% macro found_terms(notes, terms, negation) -%}
    select distinct f.reference_id, f.term, coalesce(n.factor, 1) as factor
    from (
        with words as (
            select
                reference_id,
                generate_subscripts(words, 1) as place,
                unnest(words) as word,
                unnest(words[2:]) as next_word,
                unnest(list_prepend(null, words[:-2])) as word_before
            from {{ notes }}
        ),

        -- Only a word some term starts with can match.
        starts as (
            select * from words where word in (select first_word from {{ terms }})
        ),

        pairs as (
            select reference_id, place, word_before, word || ' ' || next_word as term
            from starts
            where term in (select term from {{ terms }} where is_pair)
        ),

        singles as (
            select s.reference_id, s.word_before, s.word as term
            from starts as s
            where
                s.word in (select term from {{ terms }} where not is_pair)
                and not exists (
                    select 1 from pairs as p
                    where p.reference_id = s.reference_id and s.place in (p.place, p.place + 1)
                )
        )

        select reference_id, word_before, term from pairs
        union all
        select reference_id, word_before, term from singles
    ) as f
    left join {{ negation }} as n on n.word = f.word_before
{%- endmacro %}

{#- What each text says, as codes of a portrait: "acidity+" or "acidity-" by the sum of its terms of that axis, and
    "taste:citrus", "sweet:off dry" or "made:lees" for the words of `portrait` in ontology/tasting_taxonomy.yaml, a denied one
    left out. One row per text and code. A term of `unsaid` counts only when it is denied: the words of a page that only name
    the acidity say nothing of how much there is. -#}
{% macro review_codes(notes, terms, words, negation, unsaid=[]) -%}
    with axis_terms as (
        select term, axis, effect, split_part(term, ' ', 1) as first_word, contains(term, ' ') as is_pair
        from {{ terms }}
    ),

    other_terms as (
        select term, code, split_part(term, ' ', 1) as first_word, contains(term, ' ') as is_pair
        from {{ words }}
    )

    select f.reference_id, a.axis || case when sum(a.effect * f.factor) > 0 then '+' else '-' end as code
    from ({{ found_terms(notes, "axis_terms", negation) }}) as f
    inner join axis_terms as a on a.term = f.term
    {%- if unsaid %}
    where not (f.factor = 1 and f.term in ('{{ unsaid | join("', '") }}'))
    {%- endif %}
    group by f.reference_id, a.axis
    having sum(a.effect * f.factor) <> 0
    union
    select f.reference_id, o.code
    from ({{ found_terms(notes, "other_terms", negation) }}) as f
    inner join other_terms as o on o.term = f.term
    where f.factor = 1
{%- endmacro %}
