-- What a name of a place means, and where that place lies. A country is none of a wine's label, so ontology_names leaves it
-- out; here it is one.
select
    n.name_norm,
    a.hierarchy,
    a.colours,
    false as is_country
from {{ ref('ontology_names') }} as n
inner join {{ ref('ontology_appellations') }} as a on n.appellation_id = a.appellation_id
union all by name
select
    {{ normalise("s.called") }} as name_norm,
    a.hierarchy,
    a.colours,
    true as is_country
from {{ ref('ontology_appellations') }} as a
cross join unnest(list_append(a.aliases, a.name)) as s (called)
where a.level = 'country'
group by name_norm, a.hierarchy, a.colours
