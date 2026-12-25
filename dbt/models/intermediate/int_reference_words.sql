-- How far the words of each review move each structure axis from the baseline of the grape (ontology/tasting_taxonomy).
-- Terms are one or two words. A pair uses up its words, so "no oak" does not also count as "oak". A term right behind a
-- negating word is denied and counts the other way: "not crisp". Words that only stand between the two ("not too
-- crisp") are passed over first, and what is said another way ("far from crisp") is put into those words before that. A term
-- counts once plain and once denied, however often it is written.
-- The rules are those of ontology.text_axes in Python; tests/test_warehouse.py compares the two.
with terms as (
    select term, axis, effect, split_part(term, ' ', 1) as first_word, contains(term, ' ') as is_pair
    from {{ staged('taxonomy_terms') }}
),

passed_over as (
    select coalesce(list(word), []) as passed from {{ staged('taxonomy_negation') }} where factor is null
),

plain as (
    select reference_id, array_to_string(regexp_extract_all(lower(strip_accents(note_text)), '[a-z0-9]+'), ' ') as text
    from {{ ref('stg_reference_corpus') }}
    where note_text is not null
),

notes as (
    select
        t.reference_id,
        list_filter(
            string_split({{ in_steps("t.text", var("taste_steps")) }}, ' '), lambda w: not list_contains(p.passed, w)
        ) as words
    from plain as t
    cross join passed_over as p
),

words as (
    select
        reference_id,
        generate_subscripts(words, 1) as place,
        unnest(words) as word,
        unnest(words[2:]) as next_word,
        unnest(list_prepend(null, words[:-2])) as word_before
    from notes
),

-- Only a word some term starts with can match.
starts as (
    select * from words where word in (select first_word from terms)
),

pairs as (
    select reference_id, place, word_before, word || ' ' || next_word as term
    from starts
    where term in (select term from terms where is_pair)
),

singles as (
    select s.reference_id, s.word_before, s.word as term
    from starts as s
    where
        s.word in (select term from terms where not is_pair)
        and not exists (
            select 1 from pairs as p
            where p.reference_id = s.reference_id and s.place in (p.place, p.place + 1)
        )
),

found as (
    select distinct f.reference_id, f.term, coalesce(n.factor, 1) as factor
    from (
        select reference_id, word_before, term from pairs
        union all
        select reference_id, word_before, term from singles
    ) as f
    left join {{ staged('taxonomy_negation') }} as n on n.word = f.word_before
)

select f.reference_id, {% for axis in axes() %}
    coalesce(sum(t.effect * f.factor) filter (where t.axis = '{{ axis }}'), 0) as {{ axis }}{{ "," if not loop.last }}{% endfor %}

from found as f
inner join terms as t on t.term = f.term
group by f.reference_id
