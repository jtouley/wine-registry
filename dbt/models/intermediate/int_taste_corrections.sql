-- Which remark gives the reason that counts now for the wine of an earlier one. It follows the earlier one to what took its
-- place, unless that is about another wine, or came after it with a reason of its own.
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
        when new.is_of_something_on_record and old.is_of_something_on_record
            then list_has_any(new.subjects, old.subjects)
        else
            (new.is_of_something_on_record or new.about_name is not null)
            and (old.is_of_something_on_record or old.about_name is not null)
    end
group by old.remark_id
