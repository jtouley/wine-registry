-- The grapes that each line names of a wine, in its order, with their shares.
with named as (
    select
        wine_id,
        strength,
        recorded_at,
        unnest(grapes) as name,
        generate_subscripts(grapes, 1) as place,
        grape_shares[place] as share
    from {{ ref('int_wine_statements') }}
)

select
    n.wine_id,
    n.strength,
    n.recorded_at,
    n.name,
    n.place,
    n.share,
    g.key as grape
from named as n
left join {{ ref('int_grape_spellings') }} as g on n.name = g.name
