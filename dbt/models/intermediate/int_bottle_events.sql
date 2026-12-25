-- The event log in order, with what contradicts it. A line cannot be taken back, and two computers can each write one
-- that is sound by itself, so a contradiction must not stop the build: an event that cannot have happened is left out of
-- the bottle's history (is_possible), and mart_review_queue names it.
-- A bottle is acquired first, whatever the dates say. ingest/change.py replays the log alike.
-- A bottle that was entered by mistake never was one: nothing of it is here, nor in any table made from this one.
with events as (
    select
        *,
        event_type in ('consumed', 'gifted', 'flawed_premox') as is_the_end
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
                event_type <> 'acquired',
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
        bool_or(event_type = 'acquired') as was_acquired,
        -- Without a purchase date it is only the time the bottle was entered, and it may have been drunk before that.
        min(occurred_at) filter (where event_type = 'acquired' and purchase_date is not null) as acquired_at,
        min(place) filter (where is_the_end) as end_place,
        arg_min(event_type, place) filter (where is_the_end) as end_type,
        arg_min(occurred_at, place) filter (where is_the_end) as end_at
    from ordered
    group by bottle_id
)

select
    e.*,
    b.acquired_at,
    b.end_type,
    b.end_at,
    case
        when not b.was_acquired then 'never_acquired'
        when e.event_type = 'acquired' and e.place > 1 then 'acquired_again'
        when (e.is_the_end or e.event_type = 'opened') and e.place > b.end_place then 'after_the_end'
        when e.occurred_at < b.acquired_at then 'before_it_was_acquired'
    end as contradiction,
    contradiction is null or contradiction = 'before_it_was_acquired' as is_possible
from ordered as e
inner join bottles as b on b.bottle_id = e.bottle_id
