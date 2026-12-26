-- What a wine is made of. The strongest line counts, with its shares. When it states none, names and shares are those of the
-- strongest line that does and names all of its grapes: one written later, or one that names no other grape. Never shares
-- alone: they belong to the names beside them.
-- They come in the order of the line that counts, and what only the other one names comes last: a label that adds the
-- shares doesn't say which grape is the main one. wines.merged in Python has the same rule.
{% set place = "case when c.with_shares is not null then list_position(c.named, n.grape) end asc nulls last,"
    ~ " n.place asc" %}
with counted as (
    select
        b.wine_id,
        b.named,
        b.strength,
        min(s.strength) as with_shares
    from {{ ref('int_wine_statement_blends') }} as b
    left join {{ ref('int_wine_statement_blends') }} as s
        on
            b.wine_id = s.wine_id
            and not b.has_shares
            and s.has_shares
            and list_has_all(s.named, b.named)
            and (s.recorded_at > b.recorded_at or list_has_all(b.named, s.named))
    where b.counts
    group by b.wine_id, b.named, b.strength
)

select
    n.wine_id,
    list(n.name order by {{ place }}) as grapes,
    case when count(n.share) > 0 then list(n.share order by {{ place }}) end as grape_shares
from counted as c
inner join {{ ref('int_wine_statement_grapes') }} as n
    on c.wine_id = n.wine_id and n.strength = coalesce(c.with_shares, c.strength)
group by n.wine_id
