-- What was read on pages that count for the wine they were looked up for. An extract, an AI's answer, a reading that was taken
-- back and a page of another producer's wine are none of them (int_page_makers), nor is one that says another place or colour
-- (int_page_fit), and what a page is about is as its last reading has it. One row per reading: for each fact, take the last one
-- that gives it.
select r.* exclude (maker, is_of_another), coalesce(f.names_the_place, true) as names_the_place
from {{ ref('int_page_makers') }} as r
left join {{ ref('int_page_fit') }} as f on f.finding_id = r.finding_id
where r.is_of_another is not true and coalesce(f.otherwise, []) = []
