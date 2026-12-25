-- Every remark, and whether it counts.
select
    r.remark_id,
    r.said_on,
    r.noted_at,
    r.recorded_at,
    r.kind,
    case when not r.is_gone then r.words end as words,
    r.said_by,
    r.confirmed_on,
    r.is_own,
    case
        when r.is_gone then 'taken_back'
        when r.counts_instead = r.remark_id then case when r.is_own then 'stands' else 'waits' end
        when not r.is_replaced and c.replaces is not distinct from r.replaces and c.is_own = r.is_own then 'noted_twice'
        else 'replaced'
    end as status,
    r.replaces,
    nullif(r.counts_instead, r.remark_id) as replaced_by,
    coalesce(r.corrects, []) as corrects,
    r.gone_on as taken_back_on,
    r.about_kind,
    r.wine_ids,
    case
        when r.about_kind = 'winery' then list_transform(r.about, lambda one: {{ normalise("one") }})
        else coalesce(m.wineries, [])
    end as wineries,
    r.about_name,
    r.any_vintage,
    r.occasion,
    r.meant_for
from {{ ref('int_remark_versions') }} as r
left join {{ ref('int_remark_versions') }} as c on c.remark_id = r.counts_instead
left join (
    select i.remark_id, list(distinct {{ normalise("w.producer") }} order by {{ normalise("w.producer") }}) as wineries
    from (select remark_id, unnest(wine_ids) as wine_id from {{ ref('int_remark_versions') }}) as i
    inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = i.wine_id
    where w.producer is not null
    group by i.remark_id
) as m on m.remark_id = r.remark_id
