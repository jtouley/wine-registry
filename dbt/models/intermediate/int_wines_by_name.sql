-- The wines whose place is known, with the words of their maker and of their name, to find their like among the outside wines.
-- A grape in the name tells its own colour, or none, so such a wine is not here: nothing is guessed against it.
with place_words as (
    -- They say where a wine is from and make no name: the words of its place and of the one above it.
    select
        b.appellation_id,
        list_distinct(flatten(list(string_split(n.name_norm, ' ')))) as words
    from {{ ref('int_appellation_bases') }} as b
    inner join {{ ref('ontology_names') }} as n on n.appellation_id in (b.appellation_id, b.base_id)
    group by b.appellation_id
)

select
    c.wine_id,
    b.base_id,
    coalesce(n.colours, []) as place_colours,
    list_sort({{ maker_words("c.producer") }}) as maker_words,
    list_filter(
        {{ maker_words("c.cuvee") }},
        lambda w: not list_contains(maker_words, w)
        and not list_contains(p.words, w)
        and w not in ('1er', 'grand', 'cru')
    ) as name_words
from {{ ref('int_wine_facts') }} as c
inner join {{ ref('int_wine_appellations') }} as r on c.wine_id = r.wine_id
inner join {{ ref('int_appellation_bases') }} as b on r.appellation_id = b.appellation_id
inner join {{ ref('ontology_appellations') }} as n on r.appellation_id = n.appellation_id
left join place_words as p on r.appellation_id = p.appellation_id
where
    not exists (
        select 1
        from {{ ref('ontology_grape_names') }} as g
        where
            contains(
                ' ' || {{ normalise("concat_ws(' ', c.cuvee, c.appellation_label)") }} || ' ', ' ' || g.name_norm || ' '
            )
    )
