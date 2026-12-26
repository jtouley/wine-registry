-- The node of the ontology each wine's appellation label names. A reading of the label (int_label_readings) that names nothing
-- is tried again without the words on ageing and sweetness. The deepest node wins, and of two as deep the one read first.
-- No fuzzy match: a label that names no node is left for mart_review_queue.
-- The rules are those of ontology.resolve in Python; tests/test_warehouse.py compares the two.
with added as (
    select list(word order by word) as words
    from {{ ref('ontology_label_words') }}
    where role = 'added'
)

select
    r.wine_id,
    coalesce(n.appellation_id, m.appellation_id) as appellation_id
from {{ ref('int_label_readings') }} as r
cross join added as a
left join {{ ref('ontology_names') }} as n on r.name = n.name_norm
left join {{ ref('ontology_names') }} as m
    on m.name_norm = array_to_string(
            list_filter(string_split(r.name, ' '), lambda w: not coalesce(list_contains(a.words, w), false)), ' '
        )
where coalesce(n.appellation_id, m.appellation_id) is not null
qualify row_number() over (
        partition by r.wine_id order by coalesce(n.depth, m.depth) desc, r.preference asc, r.tier asc
    ) = 1
