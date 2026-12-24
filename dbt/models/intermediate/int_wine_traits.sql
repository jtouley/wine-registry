-- Colour, grapes and soils of every wine: what was stated, else what its appellation implies. A wine whose
-- appellation does not resolve is here too, with a null appellation_id.
with placed as (
    select
        c.wine_id,
        n.appellation_id,
        c.colour as stated_colour,
        c.is_sparkling as stated_sparkling,
        coalesce(n.colours, []) as node_colours,
        coalesce(n.grapes, []) as node_grapes,
        coalesce(g.grape_ids, []) as stated_grapes,
        case when c.soil is not null then [c.soil] else coalesce(n.soils, []) end as soils
    from {{ ref('int_wine_claims') }} as c
    left join {{ ref('int_wine_appellations') }} as r on r.wine_id = c.wine_id
    left join {{ ref('dim_appellations') }} as n on n.appellation_id = r.appellation_id
    left join {{ ref('int_wine_grapes') }} as g on g.wine_id = c.wine_id
),

-- One row per wine and authorised grape of its appellation.
authorised as (
    select p.wine_id, a.grape_id, a.place, g.colour
    from placed as p, unnest(p.node_grapes) with ordinality as a (grape_id, place)
    left join {{ staged('ontology_grapes') }} as g on g.grape_id = a.grape_id
),

-- The colour its authorised grapes share, when they all have the same one.
shared_colour as (
    select wine_id, min(colour) as colour
    from authorised
    group by wine_id
    having count(distinct colour) = 1 and count(colour) = count(*)
),

coloured as (
    select
        p.*,
        coalesce(
            p.stated_colour,
            case when len(p.node_colours) = 1 then p.node_colours[1] end,
            main.colour,
            case when p.stated_grapes = [] then s.colour end
        ) as colour
    from placed as p
    left join {{ staged('ontology_grapes') }} as main on main.grape_id = p.stated_grapes[1]
    left join shared_colour as s on s.wine_id = p.wine_id
),

-- The tulip is the glass for sparkling wine: an appellation whose style asks for it makes sparkling wine.
typed as (
    select c.*, coalesce(c.stated_sparkling, s.glass = 'tulip', false) as is_sparkling
    from coloured as c
    left join {{ staged('ontology_styles') }} as s
        on s.scope = 'appellation' and s.scope_id = c.appellation_id and s.colour = c.colour
),

-- The authorised grapes cover every colour of the appellation: a still white or red keeps those of its own.
own_colour as (
    select t.wine_id, list(a.grape_id order by a.place) as grape_ids
    from typed as t
    inner join authorised as a
        on a.wine_id = t.wine_id and a.colour = case t.colour when 'orange' then 'white' else t.colour end
    where not t.is_sparkling and t.colour <> 'rose'
    group by t.wine_id
)

select
    t.wine_id,
    t.appellation_id,
    t.colour,
    t.is_sparkling,
    case when t.stated_grapes <> [] then t.stated_grapes else coalesce(o.grape_ids, t.node_grapes) end as grapes,
    case when t.stated_grapes <> [] then 'stated' when t.node_grapes <> [] then 'appellation' else 'unknown' end
        as grapes_basis,
    t.soils
from typed as t
left join own_colour as o on o.wine_id = t.wine_id
