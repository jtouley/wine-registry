-- What the remarks that stand say, aspect by aspect, by their latest reading.
with makers as (
    select
        a.aspect_id,
        list(distinct {{ normalise("w.producer") }} order by {{ normalise("w.producer") }}) as wineries
    from {{ ref('int_taste_aspects') }} as a
    cross join unnest(a.wine_ids) as i (wine_id)
    inner join {{ ref('int_wine_enriched') }} as w on i.wine_id = w.wine_id
    where w.producer is not null
    group by a.aspect_id
)

select
    a.aspect_id,
    a.remark_id,
    a.said_on,
    a.noted_at,
    a.words,
    a.said_before,
    a.said_by,
    a.is_own,
    a.kind,
    a.meant_for,
    a.occasion,
    a.about_kind,
    case
        when a.is_of_another then a.term
        when a.about_kind = 'winery' then a.about[1]
        when a.about_kind is null then a.about_name
        when a.any_vintage and len(a.about) = 1 then coalesce(w.full_name, a.about[1])
        when len(a.wine_ids) = 1 then coalesce(w.display_name, a.wine_ids[1])
    end as subject,
    case
        when a.about_kind = 'winery' and not a.is_of_another then [{{ normalise("a.about[1]") }}]
        else coalesce(m.wineries, [])
    end as wineries,
    a.wine_ids,
    a.aspect_kind,
    case when not a.is_of_another then a.term end as term,
    a.amount,
    coalesce(other.display_name, a.than) as than,
    other.wine_id as than_wine_id,
    a.feeling,
    a.strength,
    a.sureness,
    a.quote,
    a.corrected_by,
    coalesce(a.about_kind = 'bottle', false) and exists (
        select 1
        from {{ ref('int_faulty_bottles') }} as f
        where
            list_contains(a.about, f.bottle_id)
            and {{ said_of_the_fault("a.noted_at", "f.noted_at", "f.opened_on", "f.found_on") }}
    ) as is_faulty
from {{ ref('int_taste_aspects') }} as a
left join makers as m on a.aspect_id = m.aspect_id
left join {{ ref('int_wine_enriched') }} as w
    on w.wine_id = case when a.any_vintage then a.about[1] else a.wine_ids[1] end
left join {{ ref('int_wine_enriched') }} as other on a.than = other.wine_id
