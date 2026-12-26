-- What the owner has of each maker already: the wines they bought or had a bottle of. One that is on order is bought, so it is no
-- news either. One whose order came to nothing is.
select
    {{ normalise("w.producer") }} as producer_norm,
    -- A colour that is only likely is none to leave anything out by.
    case when not starts_with(w.colour_basis, 'likely') then w.colour end as known_colour,
    -- To leave out what is known already, the usual grapes of its place are good enough.
    case when w.grapes_basis = 'stated' then w.grapes else w.usual_grapes end as known_grapes,
    len(known_grapes) > 1 or coalesce(g.is_blend, false) as is_blend
from {{ ref('int_wine_enriched') }} as w
left join {{ ref('ontology_grapes') }} as g
    on g.grape_id = case when w.grapes_basis = 'stated' then w.grapes[1] else w.usual_grapes[1] end
where
    w.producer is not null
    and (
        exists (select 1 from {{ ref('int_bought_wines') }} as b where b.wine_id = w.wine_id and b.is_bought)
        or exists (select 1 from {{ ref('int_tasting_notes') }} as n where n.wine_id = w.wine_id and n.own_bottle)
    )
group by producer_norm, known_colour, known_grapes, g.is_blend
