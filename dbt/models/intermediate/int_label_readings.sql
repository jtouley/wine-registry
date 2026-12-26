-- The ways to read what the label of each wine says of its place, up to four, in the order they are tried (preference): with
-- the cuvée behind it (a climat or cru); with the tier the cuvée states, before the rest of the cuvée and without it
-- ("Chablis" and "Les Inconnus Premier Cru"); and alone.
with labels as (
    select
        wine_id,
        {{ normalise("appellation_label") }} as label,
        {{ normalise("appellation_label || ' ' || cuvee") }} as whole,
        ' ' || {{ normalise("cuvee") }} || ' ' as cuvee
    from {{ ref('int_wine_facts') }}
)

select
    l.wine_id,
    w.word as tier,
    case when ends_with(l.label, w.word) then l.label else l.label || ' ' || w.word end as with_tier,
    unnest([2, 3]) as preference,
    case
        when preference = 2 then with_tier || ' ' || trim(replace(l.cuvee, ' ' || w.word || ' ', ' ')) else with_tier
    end as name
from labels as l
inner join {{ ref('ontology_label_words') }} as w on w.role = 'tier' and contains(l.cuvee, ' ' || w.word || ' ')
union all by name
select
    wine_id,
    '' as tier,
    1 as preference,
    whole as name
from labels
union all by name
select
    wine_id,
    '' as tier,
    4 as preference,
    label as name
from labels
