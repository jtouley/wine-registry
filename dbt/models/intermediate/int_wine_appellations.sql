-- The node of the ontology each wine's appellation label names. A label is read in up to four ways: with the cuvée
-- behind it (a climat or cru); with the tier the cuvée states, before the rest of the cuvée and without it ("Chablis"
-- and "Les Inconnus Premier Cru"); and alone. A reading that names nothing is tried again without the words on ageing
-- and sweetness. The deepest node wins, and of two as deep the one read first.
-- No fuzzy match: a label that names no node is left for mart_review_queue.
-- The rules are those of ontology.resolve in Python; tests/test_warehouse.py compares the two.
with labels as (
    select
        wine_id,
        {{ normalise("appellation_label") }} as label,
        {{ normalise("appellation_label || ' ' || cuvee") }} as whole,
        ' ' || {{ normalise("cuvee") }} || ' ' as cuvee
    from {{ ref('int_wine_claims') }}
),

tiers as (
    select l.wine_id, l.cuvee, w.word, if(ends_with(l.label, w.word), l.label, l.label || ' ' || w.word) as label
    from labels as l
    inner join {{ staged('ontology_label_words') }} as w
        on w.role = 'tier' and contains(l.cuvee, ' ' || w.word || ' ')
),

readings as (
    select wine_id, 1 as preference, '' as tier, whole as name_norm from labels
    union all
    select wine_id, 2, word, label || ' ' || trim(replace(cuvee, ' ' || word || ' ', ' ')) from tiers
    union all
    select wine_id, 3, word, label from tiers
    union all
    select wine_id, 4, '', label from labels
),

added as (
    select coalesce(list(word), []) as words from {{ staged('ontology_label_words') }} where role = 'added'
),

plainer as (
    select
        r.*,
        array_to_string(
            list_filter(string_split(r.name_norm, ' '), lambda w: not list_contains(a.words, w)), ' '
        ) as plain_name
    from readings as r
    cross join added as a
),

found as (
    select
        p.wine_id,
        p.preference,
        p.tier,
        coalesce(n.appellation_id, m.appellation_id) as appellation_id,
        coalesce(n.depth, m.depth) as depth
    from plainer as p
    left join {{ staged('ontology_names') }} as n on n.name_norm = p.name_norm
    left join {{ staged('ontology_names') }} as m on m.name_norm = p.plain_name
)

select wine_id, appellation_id
from found
where appellation_id is not null
qualify row_number() over (partition by wine_id order by depth desc, preference, tier) = 1
