-- The event log in order, with what contradicts it. A line cannot be taken back, and two computers can each write one
-- that is sound by itself, so a contradiction must not stop the build: an event that cannot have happened is left out of
-- the bottle's history (is_possible), and mart_review_queue names it.
-- A bottle is acquired first, whatever the dates say. One that was ordered is ordered first, and what became of the
-- order comes second: an arrival counts before a cancellation, since a bottle that somebody had in hand did come.
-- ingest/change.py replays the log alike.
-- A bottle that was entered by mistake never was one: nothing of it is here, nor in any table made from this one.
with events as (
    select
        *,
        event_type in ('consumed', 'gifted', 'corked', 'flawed_premox', 'flawed_other') as is_the_end,
        event_type in ('acquired', 'arrived_broken', 'cancelled') as settles_an_order
    from {{ ref('raw_bottle_events') }}
    where bottle_id not in (select bottle_id from {{ ref('raw_bottle_events') }} where event_type = 'entered_by_mistake')
),

ordered as (
    select
        *,
        -- Events written together can share a time: a bottle is then drunk last.
        row_number() over (
            partition by bottle_id
            order by
                case event_type when 'ordered' then 1 when 'acquired' then 2 when 'arrived_broken' then 3 when 'cancelled' then 4 else 5 end,
                -- Without a date an opening comes first and an end last, so that neither contradicts a date on record.
                is_the_end and occurred_at is null,
                occurred_at nulls first,
                case event_type when 'moved' then 1 when 'corrected' then 1 when 'opened' then 2 else 3 end,
                recorded_at,
                event_id
        )::integer as place
    from events
),

bottles as (
    select
        bottle_id,
        bool_or(event_type = 'ordered') as was_ordered,
        bool_or(event_type = 'acquired') as was_acquired,
        min(occurred_at) filter (where event_type = 'ordered') as ordered_at,
        -- The arrival of an order has the day that somebody named, or none. For any other bottle it is the purchase date, as
        -- it was last stated. Without one nobody said since when the bottle was here: the time it was entered is none, and
        -- it may have been drunk before that.
        case
            when bool_or(event_type = 'acquired' and order_id is not null)
                then min(occurred_at) filter (where event_type = 'acquired' and order_id is not null)
            when not bool_or(event_type = 'ordered')
                then
                    (arg_max(purchase_date, place) filter (where purchase_date is not null))::timestamp
                        at time zone {{ quoted(var("time_zone")) }} at time zone 'UTC'
        end as acquired_at,
        min(place) filter (where settles_an_order) as settled_place,
        arg_min(event_type, place) filter (where settles_an_order) as settled_type,
        arg_min_null(occurred_at, place) filter (where settles_an_order) as settled_at,
        min(place) filter (where is_the_end) as end_place,
        arg_min(event_type, place) filter (where is_the_end) as end_type,
        arg_min(occurred_at, place) filter (where is_the_end) as end_at
    from ordered
    group by bottle_id
)

select
    e.*,
    b.ordered_at,
    b.acquired_at,
    b.settled_type,
    b.settled_at,
    b.end_type,
    b.end_at,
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
        when e.occurred_at < b.acquired_at and not (b.was_ordered and e.event_type in ('ordered', 'corrected')) then 'before_it_was_acquired'
    end as contradiction,
    contradiction is null or contradiction in ('before_it_was_acquired', 'before_it_was_ordered') as is_possible
from ordered as e
inner join bottles as b on b.bottle_id = e.bottle_id
