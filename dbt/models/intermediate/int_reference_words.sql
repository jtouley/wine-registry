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

notes as ({{ review_words(ref('stg_reference_corpus'), staged('taxonomy_negation')) }}),

found as ({{ found_terms("notes", "terms", staged('taxonomy_negation')) }})

select f.reference_id, {% for axis in axes() %}
    coalesce(sum(t.effect * f.factor) filter (where t.axis = '{{ axis }}'), 0) as {{ axis }}{{ "," if not loop.last }}{% endfor %}

from found as f
inner join terms as t on t.term = f.term
group by f.reference_id
