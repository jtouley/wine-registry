-- What is stated about each wine today: what was on record after its last statement (int_wine_changes). A wine that only the
-- event log knows is here too, with nothing stated.
with stated as (
    select * exclude (record_id, recorded_at, source)
    from {{ ref('int_wine_changes') }}
    qualify row_number() over (partition by wine_id order by recorded_at desc, record_id desc) = 1
)

select * from stated
union all by name
select distinct wine_id, 'unknown' as vintage_status
from {{ ref('int_bottle_events') }}
where wine_id is not null and wine_id not in (select wine_id from stated)
