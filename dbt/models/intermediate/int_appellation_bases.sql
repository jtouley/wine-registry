-- The place that each node of the ontology counts as where only appellations are told apart: a climat or a cru as the
-- appellation it lies in, every other one as itself.
select
    n.appellation_id,
    a.appellation_id as base_id,
    a.hierarchy as base_hierarchy
from {{ ref('ontology_appellations') }} as n
inner join {{ ref('ontology_appellations') }} as a
    on starts_with(n.hierarchy || ' → ', a.hierarchy || ' → ') and a.level not in ('climat', 'cru_tier')
qualify row_number() over (partition by n.appellation_id order by length(a.hierarchy) desc, a.appellation_id asc) = 1
