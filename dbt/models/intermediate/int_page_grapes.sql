-- The grapes that each reading of a page names. Two names of one grape are one; when one of them has no share, how much there
-- is of it is not known.
with named as (
    select
        reading_id,
        unnest(grapes) as name,
        generate_subscripts(grapes, 1) as place,
        grape_shares[place] as share
    from {{ ref('int_page_readings') }}
)

select
    n.reading_id,
    g.key,
    min(n.place) as place,
    arg_min({{ clean("n.name") }}, (n.place, {{ clean("n.name") }})) as name,
    bool_and(g.grape_id is not null) as is_known,
    {{ whole_share("n.share") }} as share
from named as n
left join {{ ref('int_grape_spellings') }} as g on n.name = g.name
group by n.reading_id, g.key
