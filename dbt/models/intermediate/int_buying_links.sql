-- Which statement on buying takes the place of which. One that doesn't count takes nobody's.
select
    s.statement_id as later,
    e.statement_id as earlier
from {{ ref('int_buying_statements') }} as s
cross join unnest(s.replaces) as r (statement_id)
inner join {{ ref('int_buying_statements') }} as e on r.statement_id = e.statement_id
where s.counts
