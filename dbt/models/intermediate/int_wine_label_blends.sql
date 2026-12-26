-- The kind of blend the label names, such as a Meritage, for a wine without a stated grape: at the end of a name, where it
-- says what the wine is, not in "Claret Vineyard", nor beside the name of a grape. Of several, one that is made in the colour of
-- the wine.
with may_follow as (
    select list_append(list(word order by word), '') as words
    from {{ ref('ontology_label_words') }}
    where role = 'after_a_blend'
)

select
    t.wine_id,
    b.grape_id
from {{ ref('int_wine_labels') }} as t
inner join {{ ref('int_wine_colours') }} as k on t.wine_id = k.wine_id
inner join {{ ref('int_wine_facts') }} as c on t.wine_id = c.wine_id
cross join unnest([c.cuvee, c.classification]) as own (name)
inner join {{ ref('ontology_label_blends') }} as b
    on contains(' ' || {{ normalise("own.name") }} || ' ', ' ' || b.name_norm || ' ')
cross join may_follow as f
left join {{ ref('ontology_styles') }} as s on s.scope = 'grape' and b.grape_id = s.scope_id and k.colour = s.colour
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
qualify row_number() over (partition by t.wine_id order by s.scope_id is null asc, b.grape_id asc) = 1
