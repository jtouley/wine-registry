-- What became true of each bottle, and when: the states of int_bottle_states, each with the moment it began.
-- Where nobody named the day, it is the moment of recording: the bottle was so by then at the latest. A bottle was here
-- from the day it was bought, but where it stood is known only from the day that somebody said so. The order of the events
-- stands, whatever the moments say: a state without a day of its own can't begin after what followed it, and none begins
-- before the state in front of it.
with states as (
    select
        *,
        last_value(wine_id) over life as known_as,
        last_value(purchase_date ignore nulls) over life as bought_on
    from {{ ref('int_bottle_states') }}
    window life as (partition by bottle_id order by event_seq rows between unbounded preceding and unbounded following)
),

named as (
    select
        *,
        case
            when event_type = 'acquired' and order_id is null
                then case when bought_on is not null then least({{ start_of('bought_on') }}, recorded_at) end
            -- An event that takes the time it is written down at names no day.
            when recorded_at - occurred_at >= interval 1 second then occurred_at
        end as named_at,
        coalesce(named_at, occurred_at, recorded_at) as began_at,
        event_type = 'acquired' and {{ local('recorded_at') }}::date > {{ local('began_at') }}::date as placed_later
    from states
),

parts as (
    select
        * replace (
            case when not placed_later then storage_unit end as storage_unit,
            case when not placed_later then rack_slot end as rack_slot
        ),
        1 as part
    from named
    union all by name
    select * replace (null as named_at, recorded_at as began_at), 2 as part
    from named
    where placed_later and coalesce(storage_unit, rack_slot) is not null
),

capped as (
    select
        *,
        case when named_at is null then min(began_at) over to_the_end else began_at end as no_later_than
    from parts
    window to_the_end as (partition by bottle_id order by event_seq, part rows between current row and unbounded following)
)

select
    bottle_id,
    row_number() over so_far::integer as place,
    max(no_later_than) over so_far as valid_from,
    status,
    storage_unit,
    rack_slot,
    known_as as wine_id,
    case when named_at is null then 'recorded' else 'stated' end as valid_from_basis,
    event_id,
    recorded_at
from capped
window so_far as (partition by bottle_id order by event_seq, part rows between unbounded preceding and current row)
