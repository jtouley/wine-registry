-- The terms that a text is searched for: those that move an axis of the structure, with how far (axis), and the words a portrait
-- counts with their code (word). A term is one or two words. A pair uses up its words, so a single term also has the words that
-- make a pair of it: "oak" is none right after "no" (not_after), nor one that begins a pair before the word that ends it
-- (not_before).
with terms as (
    select
        'axis' as vocabulary,
        term,
        axis,
        effect
    from {{ ref('taxonomy_terms') }}
    union all by name
    select
        'word' as vocabulary,
        term,
        code
    from {{ ref('taxonomy_words') }}
)

select
    t.vocabulary,
    t.term,
    t.axis,
    t.effect,
    t.code,
    split_part(t.term, ' ', 1) as first_word,
    contains(t.term, ' ') as is_pair,
    coalesce(
        list(distinct split_part(p.term, ' ', 2) order by split_part(p.term, ' ', 2))
        filter (where starts_with(p.term, t.term || ' ')), []
    ) as not_before,
    coalesce(
        list(distinct split_part(p.term, ' ', 1) order by split_part(p.term, ' ', 1))
        filter (where ends_with(p.term, ' ' || t.term)), []
    ) as not_after
from terms as t
left join terms as p
    on t.vocabulary = p.vocabulary and (starts_with(p.term, t.term || ' ') or ends_with(p.term, ' ' || t.term))
group by t.vocabulary, t.term, t.axis, t.effect, t.code
