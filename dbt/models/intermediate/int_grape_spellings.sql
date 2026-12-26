-- The names of grapes as labels, people and web pages write them, with the grape each one means: the one place where such a
-- name is looked up. A name the photo cut short means a grape when it can only be one, as in ontology.grape_id. `key` tells
-- whether two names are one grape, also when the ontology knows neither.
with written as (
    select
        unnest(grapes) as name,
        {{ normalise("name") }} as name_norm
    from {{ ref('raw_wine_records') }}
    union all by name
    select
        unnest(grapes) as name,
        {{ normalise("name") }} as name_norm
    from {{ ref('raw_web_facts') }}
)

select
    w.name,
    g.grape_id,
    case when g.grape_id is null then c.grape_id end as cut_grape_id,
    coalesce(g.grape_id, w.name_norm) as key
from written as w
left join {{ ref('ontology_grape_names') }} as g on w.name_norm = g.name_norm
left join {{ ref('ontology_cut_grape_names') }} as c on w.name_norm = c.name_norm
where w.name is not null
group by w.name, w.name_norm, g.grape_id, c.grape_id
