-- The remarks that stand, with the wines on record they are about (taste.remarks.standing in Python has the same rule): not
-- taken back, and not replaced by one that wasn't. Two computers can have noted the same words, or replaced the same remark: of
-- all that goes back to the same first words one counts, the latest. Somebody else's words never count instead of the owner's,
-- whichever came later.
with said as (
    select
        r.*,
        v.first_content,
        v.since,
        list_filter(v.said_before, lambda one: one.words <> r.words) as said_before
    from {{ ref('int_taste_lines') }} as r
    inner join {{ ref('int_taste_versions') }} as v on r.remark_id = v.remark_id
    where not r.is_gone
    qualify r.is_own or not bool_or(r.is_own) over (partition by v.first_content)
),

wines as (
    select
        remark_id,
        list(distinct wine_id order by wine_id) as wine_ids
    from {{ ref('int_taste_wines') }}
    group by remark_id
)

select
    s.remark_id,
    s.said_on,
    s.given_at as noted_at,
    s.words,
    s.said_before,
    s.said_by,
    s.is_own,
    s.kind,
    s.meant_for,
    s.occasion,
    s.about_kind,
    s.about,
    s.about_name,
    s.any_vintage,
    s.corrects,
    s.first_content,
    s.since,
    coalesce(w.wine_ids, []) as wine_ids,
    case when s.about_kind = 'winery' then s.about else coalesce(w.wine_ids, []) end as subjects
from said as s
left join wines as w on s.remark_id = w.remark_id
where not exists (select 1 from said as later where later.replaces = s.remark_id)
qualify row_number() over (
        partition by s.first_content order by s.is_own desc, s.recorded_at desc, s.remark_id desc
    ) = 1
