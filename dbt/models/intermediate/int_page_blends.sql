-- The grapes that each reading of a page names, side by side: in words, and as a list of shares that can be compared.
select
    reading_id,
    list(name order by place, key) as names,
    map(list(key order by key), list(share order by key)) as shares,
    count(share) > 0 as has_shares,
    bool_and(is_known) as knows_all_grapes,
    string_agg(
        concat_ws(' ', name, regexp_replace(cast(share as varchar), '\.0$', '') || ' %'), ', ' order by place, key
    ) as said
from {{ ref('int_page_grapes') }}
group by reading_id
