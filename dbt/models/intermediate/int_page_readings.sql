-- What was read on pages that count for the wine they were looked up for. An extract, an AI's answer, a reading that was taken
-- back and a page of another producer's wine are none of them (int_page_makers), and what a page is about is as its last reading
-- has it. One row per reading: for each fact, take the last one that gives it.
select * exclude (maker, is_of_another)
from {{ ref('int_page_makers') }}
where is_of_another is not true
