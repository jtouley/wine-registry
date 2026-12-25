-- The remarks that stand, and which later one gives the reason that counts now for the wine of an earlier one.
with placed as (
    select *, case when about_kind = 'winery' then about else wine_ids end as subjects
    from {{ ref('int_remark_versions') }}
    where counts_instead = remark_id
),

-- It follows the earlier one to what took its place, unless that is about another wine, or came after it with a reason of its
-- own.
corrected as (
    select old.remark_id, arg_max(new.remark_id, new.since) as corrected_by
    from placed as new, unnest(new.corrects) as c (remark_id)
    inner join {{ ref('int_remark_versions') }} as v on v.remark_id = c.remark_id
    inner join placed as old on v.first_content = old.first_content
    where
        new.since > old.since
        and case
            when len(new.subjects) > 0 and len(old.subjects) > 0 then list_has_any(new.subjects, old.subjects)
            else (len(new.subjects) > 0 or new.about_name is not null) and (len(old.subjects) > 0 or old.about_name is not null)
        end
    group by old.remark_id
)

select
    p.* exclude (first_content, since, subjects, is_gone, gone_on, is_replaced, counts_instead),
    c.corrected_by
from placed as p
left join corrected as c on c.remark_id = p.remark_id
