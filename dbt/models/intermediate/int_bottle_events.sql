-- The event log with what contradicts it. A line cannot be taken back, and two computers can each write one that is sound
-- by itself, so a contradiction must not stop the build: an event that cannot have happened is left out of the bottle's
-- history (is_possible), and mart_review_queue names it. ingest/change.py replays the log alike.
with bottles as (
    select
        bottle_id,
        bool_or(event_type = 'ordered') as was_ordered,
        bool_or(event_type = 'acquired') as was_acquired,
        min(occurred_at) filter (where event_type = 'ordered') as ordered_at,
        -- The arrival of an order has the day that somebody named, or none. For any other bottle it is the purchase date,
        -- as it was last stated. Without one nobody said since when the bottle was here: the time it was entered is none,
        -- and it may have been drunk before that.
        case
            when bool_or(event_type = 'acquired' and order_id is not null)
                then min(occurred_at) filter (where event_type = 'acquired' and order_id is not null)
            when not was_ordered
                then {{ day_begins("arg_max(purchase_date, (place, purchase_date))") }}
        end as acquired_at,
        min(place) filter (where settles_an_order) as settled_place,
        min(place) filter (where is_the_end) as end_place
    from {{ ref('int_events_in_order') }}
    group by bottle_id
)

select
    e.event_id,
    e.bottle_id,
    e.wine_id,
    e.event_type,
    e.occurred_at,
    e.order_id,
    e.photo_sha256,
    e.storage_unit,
    e.storage_temp_c,
    e.rack_slot,
    e.merchant,
    e.purchase_price_usd,
    e.shipping_usd,
    e.duties_usd,
    e.purchase_date,
    e.expected_arrival,
    e.provenance_risk,
    e.place,
    b.ordered_at,
    b.acquired_at,
    settled.event_type as settled_type,
    settled.occurred_at as settled_at,
    ended.event_type as end_type,
    ended.occurred_at as end_at,
    case
        when not (b.was_acquired or b.was_ordered) then 'never_acquired'
        when e.event_type = 'ordered' and e.place > 1 then 'ordered_again'
        when e.event_type = 'acquired' and e.place > b.settled_place then 'acquired_again'
        when e.settles_an_order and e.event_type <> 'acquired' and not b.was_ordered then 'never_ordered'
        when e.settles_an_order and e.place > b.settled_place then 'settled_otherwise'
        when not b.was_acquired and (e.is_the_end or e.event_type in ('moved', 'opened')) then 'before_it_arrived'
        when (e.is_the_end or e.event_type = 'opened') and e.place > b.end_place then 'after_the_end'
        when e.settles_an_order and e.occurred_at < b.ordered_at then 'before_it_was_ordered'
        -- What was corrected while the bottle was on order is no contradiction.
        when e.occurred_at < b.acquired_at and not (b.was_ordered and e.event_type in ('ordered', 'corrected'))
            then 'before_it_was_acquired'
    end as contradiction,
    contradiction is null or contradiction in ('before_it_was_acquired', 'before_it_was_ordered') as is_possible
from {{ ref('int_events_in_order') }} as e
inner join bottles as b on e.bottle_id = b.bottle_id
left join {{ ref('int_events_in_order') }} as settled
    on b.bottle_id = settled.bottle_id and b.settled_place = settled.place
left join {{ ref('int_events_in_order') }} as ended on b.bottle_id = ended.bottle_id and b.end_place = ended.place
