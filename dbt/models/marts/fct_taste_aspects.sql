-- What the remarks that stand say, aspect by aspect, by their latest reading.
with latest as (
    select remark_id, arg_max(reading_id, recorded_at) as reading_id
    from {{ ref('raw_taste_readings') }}
    group by remark_id
),

aspects as (
    select
        a.*,
        r.* exclude (remark_id, recorded_at, wine_ids),
        -- What they said of another wine in the same breath is about none of these.
        a.aspect_kind = 'whole' and a.term is not null as is_of_another,
        case when a.aspect_kind = 'whole' and a.term is not null then [] else r.wine_ids end as wine_ids,
        bool_or(a.aspect_kind in ('grape', 'place')) over kind_of_wine as is_by_name
    from {{ ref('raw_taste_readings') }} as a
    inner join latest as l on l.reading_id = a.reading_id
    inner join {{ ref('int_taste_remarks') }} as r on r.remark_id = a.remark_id
    where a.aspect_kind <> 'nothing'
    window kind_of_wine as (partition by a.reading_id, coalesce(a.part_of, a.aspect_id))
    -- What may be another word than this name says nothing until they were asked, nor does what holds only with it.
    qualify not bool_or(a.name_is is not distinct from 'to_confirm') over kind_of_wine
),

of_faulty_bottles as (
    select distinct a.remark_id
    from aspects as a, unnest(a.about) as i (bottle_id)
    inner join {{ ref('int_faulty_bottles') }} as f on f.bottle_id = i.bottle_id
    where a.about_kind = 'bottle' and {{ said_of_the_fault("a.noted_at", "f") }}
),

makers as (
    select a.aspect_id, list(distinct {{ normalise("w.producer") }} order by {{ normalise("w.producer") }}) as wineries
    from aspects as a, unnest(a.wine_ids) as i (wine_id)
    inner join {{ ref('int_wine_enriched') }} as w on w.wine_id = i.wine_id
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
    a.part_of,
    case
        when a.aspect_kind in ('axis', 'word', 'style', 'other') and a.feeling <> 'let_down' and not a.is_by_name
            then a.corrected_by
    end as corrected_by,
    a.remark_id in (select remark_id from of_faulty_bottles) as is_faulty
from aspects as a
left join makers as m on m.aspect_id = a.aspect_id
left join {{ ref('int_wine_enriched') }} as w on w.wine_id = case when a.any_vintage then a.about[1] else a.wine_ids[1] end
left join {{ ref('int_wine_enriched') }} as other on other.wine_id = a.than
