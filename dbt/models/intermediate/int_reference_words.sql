-- How far the words of each review move each structure axis from the baseline of the grape (ontology/tasting_taxonomy).
-- A denied term counts the other way: "not crisp". The rules are those of ontology.text_axes in Python;
-- tests/test_warehouse.py compares the two.
select
    f.reference_id{% for axis in axes() %},
    coalesce(sum(t.effect * f.factor) filter (where t.axis = '{{ axis }}'), 0) as {{ axis }}{% endfor %}

from {{ ref('int_reference_terms') }} as f
inner join {{ ref('int_tasting_terms') }} as t on f.vocabulary = t.vocabulary and f.term = t.term
group by f.reference_id
