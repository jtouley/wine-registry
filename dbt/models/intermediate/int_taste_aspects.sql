-- Each aspect of the remarks that stand, by their latest reading, with which remark gives the reason that counts now for the wine
-- of an earlier one (corrected_by). It follows the earlier one to what took its place, unless that is about another wine, or came
-- after it with a reason of its own.
with latest as (
    select
        remark_id,
        arg_max(reading_id, (recorded_at, reading_id)) as reading_id
    from {{ ref('raw_taste_readings') }}
    group by remark_id
),

corrected as (
    select
        old.remark_id,
        arg_max(new.remark_id, (new.since, new.remark_id)) as corrected_by
    from {{ ref('int_taste_remarks') }} as new
    cross join unnest(new.corrects) as c (remark_id)
    inner join {{ ref('int_taste_versions') }} as v on c.remark_id = v.remark_id
    inner join {{ ref('int_taste_remarks') }} as old on v.first_content = old.first_content
    where
        new.since > old.since
        and case
            when len(new.subjects) > 0 and len(old.subjects) > 0 then list_has_any(new.subjects, old.subjects)
            else
                (len(new.subjects) > 0 or new.about_name is not null)
                and (len(old.subjects) > 0 or old.about_name is not null)
        end
    group by old.remark_id
)

select
    a.aspect_id,
    a.aspect_kind,
    a.term,
    a.amount,
    a.than,
    a.feeling,
    a.strength,
    a.sureness,
    a.quote,
    r.remark_id,
    r.said_on,
    r.noted_at,
    r.words,
    r.said_before,
    r.said_by,
    r.is_own,
    r.kind,
    r.meant_for,
    r.occasion,
    r.about_kind,
    r.about,
    r.about_name,
    r.any_vintage,
    -- What they said of another wine in the same breath is about none of these.
    a.aspect_kind = 'whole' and a.term is not null as is_of_another,
    case when is_of_another then [] else r.wine_ids end as wine_ids,
    case when a.aspect_kind in ('axis', 'word', 'style', 'other') then c.corrected_by end as corrected_by
from {{ ref('raw_taste_readings') }} as a
inner join latest as l on a.reading_id = l.reading_id
inner join {{ ref('int_taste_remarks') }} as r on a.remark_id = r.remark_id
left join corrected as c on r.remark_id = c.remark_id
-- What may be another word than this name says nothing until they were asked.
where a.aspect_kind <> 'nothing' and a.name_is is distinct from 'to_confirm'
