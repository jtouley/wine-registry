-- The kinds of blend that the label of a wine without a stated grape names, such as a Meritage: at the end of a name, where it
-- says what the wine is, not in "Claret Vineyard", nor beside the name of a grape.
with may_follow as (
    select list_append(list(word order by word), '') as words
    from {{ ref('ontology_label_words') }}
    where role = 'after_a_blend'
)

select
    t.wine_id,
    k.colour,
    b.grape_id
from {{ ref('int_wine_labels') }} as t
inner join {{ ref('int_wine_colours') }} as k on t.wine_id = k.wine_id
inner join {{ ref('int_wine_facts') }} as c on t.wine_id = c.wine_id
cross join unnest([c.cuvee, c.classification]) as own (name)
inner join {{ ref('ontology_label_blends') }} as b
    on contains(' ' || {{ normalise("own.name") }} || ' ', ' ' || b.name_norm || ' ')
cross join may_follow as f
where
    t.stated_grapes = []
    and list_has_all(
        f.words,
        string_split(trim(split_part(' ' || {{ normalise("own.name") }} || ' ', ' ' || b.name_norm || ' ', 2)), ' ')
    )
    and not exists (
        select 1
        from {{ ref('ontology_grape_names') }} as n
        inner join {{ ref('ontology_grapes') }} as g on n.grape_id = g.grape_id
        where not g.is_blend and contains(t.cuvee, ' ' || n.name_norm || ' ')
    )
group by t.wine_id, k.colour, b.grape_id
