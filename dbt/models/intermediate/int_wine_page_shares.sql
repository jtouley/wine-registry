-- The shares that pages state, held against the grapes they are to go to. Shares belong to the grapes of their page. They go to
-- those of another page only when it names the same ones, and to those on record when it names every one of them and the
-- largest is among them: they add no grape to what the owner or the label says. One row per wine that has none on record.
with offered as (
    select
        c.wine_id,
        c.grapes is null as is_a_pages,
        p.shares,
        unnest(coalesce(c.grapes, p.grape_names)) as name,
        generate_subscripts(coalesce(c.grapes, p.grape_names), 1) as place
    from {{ ref('int_wine_claims') }} as c
    inner join {{ ref('int_wine_page_facts') }} as p on c.wine_id = p.wine_id
    where p.shares is not null
)

select
    o.wine_id,
    list(map_extract_value(o.shares, g.key) order by o.place) as shares,
    bool_and(map_contains(o.shares, g.key)) and count(*) = count(distinct g.key) as has_each,
    case
        when o.is_a_pages then list_has_all(list(g.key), map_keys(o.shares))
        else
            list_has_any(
                list(g.key),
                list_filter(
                    map_keys(o.shares), lambda k: map_extract_value(o.shares, k) = list_max(map_values(o.shares))
                )
            )
    end as is_this_blend,
    has_each and is_this_blend as are_taken,
    has_each and not o.is_a_pages and not is_this_blend as are_anothers
from offered as o
left join {{ ref('int_grape_spellings') }} as g on o.name = g.name
group by o.wine_id, o.is_a_pages, o.shares
